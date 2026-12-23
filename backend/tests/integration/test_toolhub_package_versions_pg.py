"""升级、切换版本（真实 PostgreSQL，docs/design/store-v1.md 7.3、7.4、14.2）。仓库、对象存储是假的，
事务、锁和约束是真的。

- 升级：旧版本留着，清单、操作、配置、超时一起换成新的；切回去跟着回来，不用重新下载；
- 超出保留数的连同制品删掉，当前版本不删；
- 提交失败、密钥解不开：还是旧版本，新制品不留；
- 同时升级到一个版本只有一个成功；和卸载同时发生，不管谁先，最后什么都不剩；
- 升级时新建、修改绑定：等它结束，按新的清单校验，不会互相等死；
- 吊销的工具升级以后变成停用，由管理员启用；吊销的版本切不回去。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.outbox import OutboxEventTable
from app.core.utils import utcnow
from app.toolhub.execution.secrets import SecretColumn, decrypt_secret, function_secret_values
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.repo.packages import SqlPackageStore
from app.toolhub.store_tables import StorePackageVersionTable
from app.toolhub.tables import InstalledToolTable, ToolBindingTable, ToolOperationTable
from tests.helpers.agent_seed import seed_agent
from tests.helpers.agentpkg import config_schema, function_package, operation
from tests.helpers.pg_race import RACE_TIMEOUT_SECONDS, race_behind, wait_for_lock_waiters
from tests.helpers.toolhub_admin_app import API, CIPHER
from tests.helpers.toolhub_function_support import (
    LOST_CIPHER,
    OTHER_SECRET_VALUE,
    SECRET_VALUE,
    sealed,
)
from tests.helpers.toolhub_package_pg import (
    TOOLS,
    PackagePgScene,
    PackageState,
    package_pg_scene,
)
from tests.helpers.toolhub_package_support import FakeArchives

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

UPGRADE = "toolhub.package.upgrade"
ACTIVATE = "toolhub.package.activate"
OPERATIONS_TOPIC = "toolhub.operations.changed"
STRING = {"type": "string"}
SECRET = {"type": "string", "x-secret": True}

OLD = function_package(
    "1.0.0",
    operations=[operation("count_words"), operation("split_text")],
    config=config_schema(api_key=SECRET, token=SECRET, region=STRING),
)
NEW = function_package(
    "1.1.0",
    operations=[
        operation("count_words", description="按新的规则统计"),
        operation("send", side_effect=True),
    ],
    config=config_schema(api_key=SECRET, region=STRING),
    permissions={"network": ["api.example.com"], "limits": {"timeoutSeconds": 10}},
)


@pytest.fixture
async def scene(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[PackagePgScene]:
    async with package_pg_scene(pg_session_factory, test_settings) as built:
        yield built


async def _installed_old(scene: PackagePgScene) -> str:
    """装着旧版本，目录里两个版本都有。"""
    tool_id = await scene.installed(OLD)
    await scene.publish(OLD, NEW)
    return tool_id


async def _configure(scene: PackagePgScene, tool_id: str, body: dict[str, Any]) -> None:
    etag = (await scene.client.get(f"{TOOLS}/{tool_id}")).json()["etag"]
    url = f"{TOOLS}/{tool_id}/package/config"
    response = await scene.client.put(url, json=body, headers={"If-Match": etag})
    assert response.status_code == 200, response.text


def _secrets(tool: InstalledToolTable) -> dict[str, str]:
    assert tool.secret_enc is not None
    plain = decrypt_secret(CIPHER, SecretColumn.TOOL_CREDENTIAL, tool.id, tool.secret_enc)
    return function_secret_values(plain)


async def _description(scene: PackagePgScene, name: str) -> str:
    rows = {row.name: row for row in await scene.rows(ToolOperationTable)}
    definition = rows[name].approved_definition
    assert definition is not None
    return str(definition["description"])


# ---------------------------------------------------------------- 升级，再切回去


async def test_upgrade_and_switch_back(scene: PackagePgScene) -> None:
    tool_id = await _installed_old(scene)
    secrets = {"api_key": SECRET_VALUE, "token": OTHER_SECRET_VALUE}
    await _configure(scene, tool_id, {"config": {"region": "us"}, "secrets": secrets})

    upgraded = await scene.upgrade(tool_id, NEW)

    assert upgraded.status_code == 200, upgraded.text
    out = upgraded.json()
    assert (out["package"]["version"], out["status"], out["timeout_ms"]) == (
        "1.1.0",
        "enabled",
        10_000,
    )
    state = await scene.state()
    assert state.versions == {"1.0.0": "retained", "1.1.0": "current"}
    assert state.operations == {
        "count_words": "approved",
        "send": "approved",
        "split_text": "removed",
    }
    assert state.archives == await scene.archives(OLD, NEW)
    assert await _description(scene, "count_words") == "按新的规则统计"
    tool = await scene.tool(tool_id)
    assert (tool.package_version, tool.sha256, tool.manifest) == ("1.1.0", NEW.sha256, NEW.manifest)
    assert (tool.config, _secrets(tool)) == ({"region": "us"}, {"api_key": SECRET_VALUE})
    (audit,) = await scene.audits(UPGRADE)
    assert (audit.summary["previous_version"], audit.summary["version"]) == ("1.0.0", "1.1.0")
    assert audit.summary["permissions"]["expanded"] is True
    assert audit.summary["cleared_tool_config"] == ["token"]
    assert SECRET_VALUE not in str(audit.summary)

    scene.ports.store.fetched.clear()
    switched = await scene.activate(tool_id, OLD)

    assert switched.status_code == 200, switched.text
    assert switched.json()["package"]["version"] == "1.0.0"
    state = await scene.state()
    assert state.versions == {"1.0.0": "current", "1.1.0": "retained"}
    assert state.operations == {
        "count_words": "approved",
        "send": "removed",
        "split_text": "approved",
    }
    assert await _description(scene, "count_words") == "count_words 的说明"
    tool = await scene.tool(tool_id)
    assert (tool.sha256, tool.manifest) == (OLD.sha256, OLD.manifest)
    assert scene.ports.store.fetched == []
    (audit,) = await scene.audits(ACTIVATE)
    assert (audit.summary["previous_version"], audit.summary["version"]) == ("1.1.0", "1.0.0")
    events = [row for row in await scene.rows(OutboxEventTable) if row.topic == OPERATIONS_TOPIC]
    assert [row.payload["tool_id"] for row in events] == [tool_id, tool_id]


async def test_old_versions_are_dropped_with_their_archives(scene: PackagePgScene) -> None:
    scene.harness.settings.toolhub_package_versions_kept = 2
    packages = [function_package(version) for version in ("1.0.0", "1.1.0", "1.2.0")]
    first, second, third = packages
    tool_id = await scene.installed(first)
    await scene.publish(*packages)

    for package in (second, third):
        response = await scene.upgrade(tool_id, package)
        assert response.status_code == 200, response.text

    state = await scene.state()
    assert state.versions == {"1.1.0": "retained", "1.2.0": "current"}
    assert state.archives == await scene.archives(second, third)
    gone = await scene.activate(tool_id, first)
    assert (gone.status_code, gone.json()["code"]) == (404, "PACKAGE_VERSION_NOT_FOUND")


async def test_a_refused_commit_keeps_the_old_version(scene: PackagePgScene) -> None:
    tool_id = await _installed_old(scene)
    before = await scene.state()

    async with scene.refuse_commits():
        response = await scene.upgrade(tool_id, NEW)

    assert response.status_code == 500
    assert await scene.state() == before
    assert before.archives == await scene.archives(OLD)
    assert (await scene.upgrade(tool_id, NEW)).status_code == 200


async def test_unreadable_secrets_keep_the_old_version(scene: PackagePgScene) -> None:
    """升级、切换要删掉 token，存着的解不开：什么都没变，新制品也不留。重新填写以后能换。"""
    tool_id = await _installed_old(scene)
    assert (await scene.upgrade(tool_id, NEW)).status_code == 200
    assert (await scene.activate(tool_id, OLD)).status_code == 200
    tool = await scene.tool(tool_id)
    values = {"api_key": SECRET_VALUE, "token": OTHER_SECRET_VALUE}
    tool.secret_enc, tool.secret_hints = sealed(
        LOST_CIPHER, SecretColumn.TOOL_CREDENTIAL, tool_id, values
    )
    await scene.save(tool)
    newer = function_package("1.2.0", config=config_schema(api_key=SECRET))
    await scene.publish(OLD, NEW, newer)
    before = await scene.state()

    refused = [await scene.activate(tool_id, NEW), await scene.upgrade(tool_id, newer)]

    assert [(item.status_code, item.json()["code"]) for item in refused] == [
        (409, "PACKAGE_SECRETS_UNREADABLE")
    ] * 2
    assert await scene.state() == before
    assert (await scene.tool(tool_id)).secret_enc == tool.secret_enc
    assert await scene.failures() == [
        (ACTIVATE, "PACKAGE_SECRETS_UNREADABLE"),
        (UPGRADE, "PACKAGE_SECRETS_UNREADABLE"),
    ]
    await _configure(scene, tool_id, {"config": {}, "secrets": {"api_key": SECRET_VALUE}})
    assert (await scene.upgrade(tool_id, newer)).status_code == 200
    assert _secrets(await scene.tool(tool_id)) == {"api_key": SECRET_VALUE}


# ---------------------------------------------------------------- 同时发生


async def test_only_one_of_two_upgrades_at_once_succeeds(
    scene: PackagePgScene, pg_engine: AsyncEngine
) -> None:
    tool_id = await _installed_old(scene)

    async def gate(session: AsyncSession) -> None:
        await SqlPackageStore(session).lock_package(OLD.id)

    calls = [scene.upgrade(tool_id, NEW), scene.upgrade(tool_id, NEW)]
    in_flight, responses = await race_behind(gate, scene.factory, pg_engine, calls)

    assert in_flight == 2
    assert sorted(response.status_code for response in responses) == [200, 409]
    (refused,) = [response for response in responses if response.status_code == 409]
    assert refused.json()["code"] == "PACKAGE_VERSION_NOT_NEWER"
    state = await scene.state()
    assert state.versions == {"1.0.0": "retained", "1.1.0": "current"}
    assert state.archives == await scene.archives(OLD, NEW)


@pytest.mark.parametrize(("first", "upgraded"), [("upgrade", 200), ("uninstall", 404)])
async def test_an_upgrade_and_an_uninstall_at_once_leave_nothing(
    scene: PackagePgScene, pg_engine: AsyncEngine, first: str, upgraded: int
) -> None:
    """都等着锁工具行，先来的先得到。升级在前，卸载连新版本一起删；卸载在前，升级什么都没写。"""
    tool_id = await _installed_old(scene)
    calls = {
        "upgrade": lambda: scene.upgrade(tool_id, NEW),
        "uninstall": lambda: scene.client.delete(f"{TOOLS}/{tool_id}"),
    }
    order = sorted(calls, key=lambda name: name != first)
    racing: dict[str, asyncio.Future[httpx.Response]] = {}
    async with scene.factory() as gate:
        await SqlPackageStore(gate).lock_tool(tool_id)
        for waiting, name in enumerate(order, start=1):
            racing[name] = asyncio.ensure_future(calls[name]())
            assert await wait_for_lock_waiters(pg_engine, waiting, racing[name]) == waiting
        await gate.rollback()
    results = {
        name: (await asyncio.wait_for(call, RACE_TIMEOUT_SECONDS)).status_code
        for name, call in racing.items()
    }

    assert results == {"upgrade": upgraded, "uninstall": 204}
    state = await scene.state()
    assert state == PackageState(topics=state.topics)


# ---------------------------------------------------------------- 升级时改绑定


@dataclass
class _HeldArchives(FakeArchives):
    """写到一半停住，release 放开才继续。升级这时锁着工具行，别的请求看到的还是旧版本。"""

    saving: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)

    async def save(self, key: str, data: bytes) -> None:
        self.saving.set()
        await self.release.wait()
        await super().save(key, data)


async def _bindings_url(scene: PackagePgScene) -> str:
    async with scene.factory() as session:
        agent = await seed_agent(session, owner_id=scene.user_id)
        await session.commit()
    return f"{API}/agents/{agent.id}/tool-bindings"


async def _bind(scene: PackagePgScene, url: str, tool_id: str) -> tuple[str, dict[str, str]]:
    """只启用 count_words 的绑定：(它的地址, 修改时带的请求头)。"""
    body = {"tool_id": tool_id, "enabled_operations": ["count_words"]}
    response = await scene.client.post(url, json=body)
    assert response.status_code == 201, response.text
    out = response.json()
    return f"{url}/{out['id']}", {"If-Match": out["etag"]}


@pytest.mark.parametrize("change", ["create", "update"])
async def test_a_binding_changed_during_an_upgrade_follows_the_new_manifest(
    scene: PackagePgScene, pg_engine: AsyncEngine, change: str
) -> None:
    """升级还没提交，绑定的改动要等它：新版本去掉的配置项、操作不会写进来。"""
    tool_id = await _installed_old(scene)
    assert (await scene.patch(tool_id, credential_mode="per_binding")).status_code == 200
    url = await _bindings_url(scene)
    bound, headers = await _bind(scene, url, tool_id)
    before = {row.id: (row.version, row.secret_enc) for row in await scene.rows(ToolBindingTable)}
    archives = _HeldArchives(objects=scene.ports.archives.objects)
    scene.ports.archives = archives
    scene.harness.app.state.toolhub_packages = scene.ports.ports()
    override = {"secrets": {"token": OTHER_SECRET_VALUE}}
    body = {"tool_id": tool_id, "enabled_operations": ["count_words"], "config_override": override}
    calls = {
        "create": lambda: scene.client.post(url, json=body),
        "update": lambda: scene.client.patch(
            bound, json={"enabled_operations": ["count_words", "split_text"]}, headers=headers
        ),
    }

    upgrading = asyncio.ensure_future(scene.upgrade(tool_id, NEW))
    await asyncio.wait_for(archives.saving.wait(), RACE_TIMEOUT_SECONDS)
    changing = asyncio.ensure_future(calls[change]())
    waiting = await wait_for_lock_waiters(pg_engine, 1, changing)
    archives.release.set()
    upgraded = await asyncio.wait_for(upgrading, RACE_TIMEOUT_SECONDS)
    refused = await asyncio.wait_for(changing, RACE_TIMEOUT_SECONDS)

    assert (waiting, upgraded.status_code) == (1, 200)
    codes = {"create": "FUNCTION_CONFIG_INVALID", "update": "TOOL_OPERATION_NOT_CALLABLE"}
    assert (refused.status_code, refused.json()["code"]) == (400, codes[change])
    rows = await scene.rows(ToolBindingTable)
    assert {row.id: (row.version, row.secret_enc) for row in rows} == before


@pytest.mark.parametrize("first", ["update", "upgrade"])
async def test_an_upgrade_and_a_binding_update_do_not_deadlock(
    scene: PackagePgScene, pg_engine: AsyncEngine, first: str
) -> None:
    """per_binding 的升级也要锁绑定行。两边都先锁工具行再锁绑定行，谁先来都能做完。"""
    tool_id = await _installed_old(scene)
    assert (await scene.patch(tool_id, credential_mode="per_binding")).status_code == 200
    bound, headers = await _bind(scene, await _bindings_url(scene), tool_id)
    calls = {
        "update": lambda: scene.client.patch(
            bound, json={"rate_limit_per_minute": 30}, headers=headers
        ),
        "upgrade": lambda: scene.upgrade(tool_id, NEW),
    }
    racing: list[asyncio.Future[httpx.Response]] = []
    async with scene.factory() as gate:
        await SqlPackageStore(gate).lock_tool_bindings(tool_id)
        for waiting, name in enumerate(sorted(calls, key=lambda name: name != first), start=1):
            racing.append(asyncio.ensure_future(calls[name]()))
            assert await wait_for_lock_waiters(pg_engine, waiting, racing[-1]) == waiting
        await gate.rollback()
    responses = [await asyncio.wait_for(call, RACE_TIMEOUT_SECONDS) for call in racing]

    assert [response.status_code for response in responses] == [200, 200]
    (row,) = await scene.rows(ToolBindingTable)
    assert row.rate_limit_per_minute == 30
    assert (await scene.tool(tool_id)).package_version == NEW.version


async def test_binding_a_tool_that_is_being_uninstalled(
    scene: PackagePgScene, pg_engine: AsyncEngine
) -> None:
    """卸载在前：等它提交以后，工具已经没有了。"""
    tool_id = await _installed_old(scene)
    url = await _bindings_url(scene)
    body = {"tool_id": tool_id, "enabled_operations": ["count_words"]}
    async with scene.factory() as gate:
        await SqlPackageStore(gate).lock_tool(tool_id)
        uninstalling = asyncio.ensure_future(scene.client.delete(f"{TOOLS}/{tool_id}"))
        assert await wait_for_lock_waiters(pg_engine, 1, uninstalling) == 1
        binding = asyncio.ensure_future(scene.client.post(url, json=body))
        assert await wait_for_lock_waiters(pg_engine, 2, binding) == 2
        await gate.rollback()
    gone = await asyncio.wait_for(uninstalling, RACE_TIMEOUT_SECONDS)
    refused = await asyncio.wait_for(binding, RACE_TIMEOUT_SECONDS)

    assert gone.status_code == 204, gone.text
    assert (refused.status_code, refused.json()["code"]) == (404, "TOOL_NOT_FOUND")
    assert await scene.rows(ToolBindingTable) == []


# ---------------------------------------------------------------- 吊销


async def _revoke(scene: PackagePgScene, tool_id: str) -> None:
    """仓库同步在当前版本被吊销时写的几处（6.5）。"""
    listed = {
        "status": "revoked",
        "revoked_reason": "vulnerability",
        "revoked_note": "",
        "revoked_at": utcnow(),
    }
    async with scene.factory() as session:
        await session.execute(
            update(StorePackageVersionTable)
            .where(StorePackageVersionTable.version == OLD.version)
            .values(**listed)
        )
        await session.execute(update(ToolPackageVersionTable).values(status="revoked"))
        await session.execute(
            update(InstalledToolTable)
            .where(InstalledToolTable.id == tool_id)
            .values(status="revoked", version=InstalledToolTable.version + 1)
        )
        await session.commit()


async def test_upgrading_a_revoked_tool(scene: PackagePgScene) -> None:
    tool_id = await _installed_old(scene)
    await _revoke(scene, tool_id)
    enable = f"{TOOLS}/{tool_id}/enable"
    refused = await scene.client.post(enable)
    assert (refused.status_code, refused.json()["code"]) == (409, "TOOL_REVOKED")

    upgraded = await scene.upgrade(tool_id, NEW)

    assert upgraded.status_code == 200, upgraded.text
    out = upgraded.json()
    assert (out["status"], out["package"]["revocation"]) == ("disabled", None)
    assert (await scene.state()).versions == {"1.0.0": "revoked", "1.1.0": "current"}
    assert (await scene.client.post(enable)).json()["status"] == "enabled"
    back = await scene.activate(tool_id, OLD)
    assert (back.status_code, back.json()["code"]) == (409, "PACKAGE_VERSION_REVOKED")
