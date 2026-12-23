"""吊销在一个周期内生效（docs/design/store-v1.md 6.5、14.2），真实 PostgreSQL。

- 仓库发布吊销后跑一次同步，装着的当前版本和工具都变成 revoked；草稿校验报 TOOL_REVOKED，线上调用报
  REPUBLISH_REQUIRED，不再执行；审计和 outbox 事件在同一个事务里；
- 保留的旧版本被吊销时只标那个版本，撤回什么都不改；
- 目录没变也对照一遍；和升级同时发生时，按升级以后的当前版本判断；
- 元数据过期、一直同步不成功时，已经装好的工具照常调用（6.4）。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.utils import utcnow
from app.toolhub.execution.service_impl import ExecutionOverrides, ToolhubServiceImpl
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.repo.packages import SqlPackageStore
from app.toolhub.service import ToolCallContext, ToolhubDeps
from app.toolhub.store_client.sync import SyncOutcome
from app.toolhub.tables import InstalledToolTable
from tests.helpers.agentpkg import SamplePackage, function_package
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.knowledge_fakes import FakeObjectStorage
from tests.helpers.pg_race import wait_for_lock_waiters
from tests.helpers.store_scene import StoreScene
from tests.helpers.toolhub_admin_seed import make_binding, make_link
from tests.helpers.toolhub_execution_fakes import (
    AGENT_A,
    CIPHER,
    PUBLISHER,
    FakeGrantStore,
    allow_target,
)
from tests.helpers.toolhub_function_fakes import FakeExecutor, ok_reply
from tests.helpers.toolhub_package_support import installed_package
from tests.helpers.tuf_repo import serve_store

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

V1 = function_package("1.0.0")
V2 = function_package("1.1.0")
OTHER = function_package("1.0.0", package_id="com.example/other-tools", displayName="别的工具")
OPERATION = "count_words"
WAIT_SECONDS = 10


@pytest.fixture
async def scene(
    pg_session_factory: Factory, test_settings: Settings, tmp_path: Path
) -> AsyncIterator[StoreScene]:
    with serve_store() as store:
        store.repo.publish(V1, V2, OTHER)
        yield StoreScene(store, store.settings(test_settings, tmp_path), pg_session_factory)


# ---------------------------------------------------------------- 当前版本


class _Caller:
    """智能体绑定了这个工具，从发布校验和线上调用两边看它能不能用。"""

    def __init__(self, scene: StoreScene, package: SamplePackage) -> None:
        self.executor = FakeExecutor(replies=[ok_reply({"count": 2})])
        storage = FakeObjectStorage()
        self._storage, self._package = storage, package
        self._service = ToolhubServiceImpl(
            ToolhubDeps(
                settings=scene.settings,
                session_factory=scene.factory,
                cipher=CIPHER,
                grant_store_factory=lambda _session: FakeGrantStore(),
                storage=storage,
            ),
            overrides=ExecutionOverrides(
                audit=MemoryAuditSink(), target_check=allow_target, executor=self.executor
            ),
        )
        self._binding_id = ""

    async def bind(self, scene: StoreScene, tool: InstalledToolTable) -> None:
        binding = make_binding(tool, AGENT_A, "text")
        async with scene.factory() as session:
            session.add(binding)
            await session.flush()
            session.add(make_link(binding, OPERATION, f"text_{OPERATION}"))
            await session.commit()
        self._binding_id = binding.id
        [version] = await scene.rows(ToolPackageVersionTable)
        self._storage.upload(version.object_key, self._package.data)

    async def issues(self) -> list[str]:
        refs = [(self._binding_id, OPERATION)]
        found = await self._service.check_bindings(str(AGENT_A), refs, PUBLISHER)
        return [item.code for item in found]

    async def call(self) -> tuple[str, str | None]:
        ctx = ToolCallContext(
            run_id="run_pg",
            step_id="step_1",
            node_path="tool1",
            call_id="node",
            idempotency_key="idem-store-revoke-0001",
            user_id="usr_runner",
            agent_id=str(AGENT_A),
            agent_version_id=None,
            deadline=time.monotonic() + 120,
        )
        result = await self._service.call_operation(self._binding_id, OPERATION, {"text": "a"}, ctx)
        return result.status, result.error_code

    async def close(self) -> None:
        await self._service.aclose()


async def test_revoked_tool_stops_after_one_sync(scene: StoreScene) -> None:
    await scene.sync()
    tool = await scene.install(V1)
    caller = _Caller(scene, V1)
    await caller.bind(scene, tool)
    assert "TOOL_REVOKED" not in await caller.issues()
    assert await caller.call() == ("succeeded", None)

    scene.repo.revoke(V1, reason="malicious", note="会往外传数据")
    assert await scene.sync() == SyncOutcome.SUCCEEDED

    revoked = await scene.tool(tool.id)
    assert (revoked.status, revoked.package_version) == ("revoked", "1.0.0")
    assert revoked.version == tool.version + 1
    assert await scene.versions(tool.id) == {"1.0.0": "revoked"}
    assert await caller.issues() == ["TOOL_REVOKED"]
    assert await caller.call() == ("failed", "REPUBLISH_REQUIRED")
    assert len(caller.executor.requests) == 1
    await caller.close()

    [audit] = await scene.audits()
    assert (audit.action, audit.outcome, audit.actor_type, audit.actor_id) == (
        "toolhub.package.revoked",
        "success",
        "system",
        None,
    )
    assert (audit.resource_type, audit.resource_id, audit.resource_name) == (
        "tool",
        tool.id,
        tool.name,
    )
    assert audit.summary == {
        "package_id": V1.id,
        "version": "1.0.0",
        "reason": "malicious",
        "current": True,
    }
    [event] = await scene.events()
    assert (event.topic, event.payload) == (
        "toolhub.tool.changed",
        {"tool_id": tool.id, "status": "revoked", "version": tool.version + 1},
    )


async def test_revocation_is_recorded_once(scene: StoreScene) -> None:
    """后面的同步不再重复记，工具的版本号也不再动。"""
    tool = await scene.install(V1)
    scene.repo.revoke(V1)
    for _ in range(3):
        await scene.sync()
    scene.repo.publish(function_package("1.2.0"))
    await scene.sync()
    assert (await scene.tool(tool.id)).version == tool.version + 1
    assert len(await scene.audits()) == len(await scene.events()) == 1


async def test_disabled_tool_is_revoked_too(scene: StoreScene) -> None:
    """停用着的也要标出来：不然管理员还能把它启用。"""
    tool = await scene.install(V1, status="disabled")
    scene.repo.revoke(V1)
    await scene.sync()
    assert (await scene.tool(tool.id)).status == "revoked"


# ---------------------------------------------------------------- 只标版本，或者不动


async def test_revoked_retained_version_leaves_the_tool_alone(scene: StoreScene) -> None:
    tool = await scene.install(V2, V1)
    scene.repo.revoke(V1)
    await scene.sync()
    after = await scene.tool(tool.id)
    assert (after.status, after.version) == ("enabled", tool.version)
    assert await scene.versions(tool.id) == {"1.1.0": "current", "1.0.0": "revoked"}
    [audit] = await scene.audits()
    assert audit.summary["current"] is False
    assert await scene.events() == []


async def test_current_and_retained_versions_revoked_together(scene: StoreScene) -> None:
    tool = await scene.install(V2, V1)
    scene.repo.revoke(V1, V2)
    await scene.sync()
    assert (await scene.tool(tool.id)).status == "revoked"
    assert await scene.versions(tool.id) == {"1.1.0": "revoked", "1.0.0": "revoked"}
    summaries = [row.summary for row in await scene.audits()]
    assert {(item["version"], item["current"]) for item in summaries} == {
        ("1.0.0", False),
        ("1.1.0", True),
    }


async def test_withdrawn_version_keeps_working(scene: StoreScene) -> None:
    tool = await scene.install(V1)
    scene.repo.withdraw(V1)
    await scene.sync()
    assert (await scene.tool(tool.id)).status == "enabled"
    assert await scene.versions(tool.id) == {"1.0.0": "current"}
    assert await scene.audits() == []


async def test_only_the_same_package_and_version_is_revoked(scene: StoreScene) -> None:
    """同一个版本号的别的包、同一个包的别的版本都不受影响。"""
    newer = await scene.install(V2)
    other = await scene.install(OTHER)
    scene.repo.revoke(V1)
    await scene.sync()
    assert (await scene.tool(newer.id)).status == "enabled"
    assert (await scene.tool(other.id)).status == "enabled"


# ---------------------------------------------------------------- 时机


async def test_versions_installed_after_the_revocation_are_found(scene: StoreScene) -> None:
    """吊销清单早就同步过、没再变：之后才出现的版本，下一次同步照样停用。"""
    scene.repo.revoke(V1)
    await scene.sync()
    tool = await scene.install(V1)
    scene.store.requests.clear()
    await scene.sync()
    assert [path for path in scene.store.requests if path.startswith("targets/")] == []
    assert (await scene.tool(tool.id)).status == "revoked"


async def test_upgrade_that_commits_first_keeps_the_tool_running(
    scene: StoreScene, pg_engine: AsyncEngine
) -> None:
    """同步正要停用工具时，管理员的升级先提交了：当前版本已经不是被吊销的那个，只标旧版本。"""
    tool = await scene.install(V1, V2)
    scene.repo.revoke(V1)
    async with scene.factory() as upgrading:
        locked = await SqlPackageStore(upgrading).lock_tool(tool.id)
        assert locked is not None
        running = asyncio.create_task(scene.sync())
        assert await wait_for_lock_waiters(pg_engine, 1, running) == 1
        locked.package_version = V2.version
        for version, status in ((V1.version, "retained"), (V2.version, "current")):
            await upgrading.execute(
                update(ToolPackageVersionTable)
                .where(ToolPackageVersionTable.version == version)
                .values(status=status)
            )
        await upgrading.commit()
    assert await asyncio.wait_for(running, WAIT_SECONDS) == SyncOutcome.SUCCEEDED

    after = await scene.tool(tool.id)
    assert (after.status, after.package_version) == ("enabled", "1.1.0")
    assert await scene.versions(tool.id) == {"1.0.0": "revoked", "1.1.0": "current"}


async def test_install_that_commits_first_is_revoked_by_the_same_sync(
    scene: StoreScene, pg_engine: AsyncEngine
) -> None:
    """安装锁着目录的那一行时，同步要改它得等；等到以后，刚装上的工具在这一次就停用。"""
    await scene.sync()
    scene.repo.revoke(V1)
    installed = installed_package(V1)
    async with scene.factory() as installing:
        listed = await SqlPackageStore(installing).lock_store_version(V1.id, V1.version)
        assert listed is not None and listed.status == "published"
        running = asyncio.create_task(scene.sync())
        assert await wait_for_lock_waiters(pg_engine, 1, running) == 1
        installing.add(installed.tool)
        await installing.flush()
        installing.add_all(installed.rows)
        await installing.commit()
    assert await asyncio.wait_for(running, WAIT_SECONDS) == SyncOutcome.SUCCEEDED
    assert (await scene.tool(installed.tool.id)).status == "revoked"


async def test_installed_tools_keep_working_when_the_index_expires(scene: StoreScene) -> None:
    """仓库没人重签、信任的元数据也过期了：不能再安装，装好的不自动停用。"""
    await scene.sync()
    tool = await scene.install(V1)
    caller = _Caller(scene, V1)
    await caller.bind(scene, tool)
    past = utcnow() - timedelta(hours=1)
    await scene.set_state(expires_at=past)
    scene.repo.sign_timestamp(expires=past)
    assert await scene.sync() == SyncOutcome.FAILED
    assert (await scene.state()).last_error_code == "STORE_METADATA_EXPIRED"
    assert await caller.call() == ("succeeded", None)
    assert (await scene.tool(tool.id)).status == "enabled"
    await caller.close()


async def test_failed_sync_revokes_nothing(scene: StoreScene) -> None:
    """吊销和目录一起提交：这一次的目录不能用时，工具也不动，等下一次。"""
    tool = await scene.install(V1, V2)
    scene.repo.revoke(V1)
    catalog = scene.repo.catalog()
    catalog["packages"][0]["summary"] = "\x00"
    scene.repo.release(catalog=catalog)
    assert await scene.sync() == SyncOutcome.FAILED
    assert (await scene.tool(tool.id)).status == "enabled"
    scene.repo.release()
    assert await scene.sync() == SyncOutcome.SUCCEEDED
    assert (await scene.tool(tool.id)).status == "revoked"
