"""安装仓库里的包（真实 PostgreSQL，docs/design/store-v1.md 7.2、14.2）。仓库、运行环境、对象存储是
假的，事务、锁和约束是真的。

- 装上：工具、版本、操作、默认授权、审计和 outbox 事件在同一个事务里，制品写进对象存储，默认停用；
- 被篡改的包、权限和确认的不一样、撤回的版本、L3：装不上，库里和对象存储里什么都没有，只有一条失败
  审计；
- 写对象存储失败、写库到一半失败、提交失败：什么都不留，制品也删掉，恢复以后能再装；
- 同时安装同一个包只有一个成功；名字被别人抢先、版本在下载时被吊销的都装不上；
- Idempotency-Key 相同的请求只装一次。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.outbox import OutboxEventTable
from app.core.utils import utcnow
from app.iam.permissions import Level
from app.iam.tables import ResourceGrantTable
from app.toolhub.admin import package_install
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.packages.ports import ArchiveUnavailableError
from app.toolhub.repo.packages import SqlPackageStore
from app.toolhub.store_tables import StorePackageVersionTable
from app.toolhub.tables import ToolOperationTable
from tests.helpers.agentpkg import (
    SamplePackage,
    catalog_rows,
    config_schema,
    flip_byte,
    function_package,
    skill_package,
)
from tests.helpers.pg_race import RACE_TIMEOUT_SECONDS, race_behind, wait_for_lock_waiters
from tests.helpers.toolhub_admin_seed import make_tool
from tests.helpers.toolhub_package_pg import PackagePgScene, PackageState, package_pg_scene

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

ACTION = "toolhub.package.install"
NOTHING = PackageState()


@pytest.fixture
async def scene(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[PackagePgScene]:
    async with package_pg_scene(pg_session_factory, test_settings) as built:
        yield built


async def _refused(scene: PackagePgScene, package: SamplePackage, code: str, **body: Any) -> None:
    """409，什么都没写，记了一条失败审计。"""
    response = await scene.install(package, **body)
    assert (response.status_code, response.json()["code"]) == (409, code)
    assert await scene.state() == NOTHING
    assert await scene.failures() == [(ACTION, code)]


# ---------------------------------------------------------------- 装上


async def test_everything_is_written_together(scene: PackagePgScene) -> None:
    package = skill_package(config=config_schema(), permissions={"network": ["api.example.com"]})
    await scene.publish(package)

    response = await scene.install(package, name="视频发布")

    assert response.status_code == 201, response.text
    out = response.json()
    assert (out["type"], out["source"], out["status"]) == ("skill", "store", "disabled")
    assert (out["operation_count"], out["package"]["version"]) == (2, "1.0.0")
    tool = await scene.tool(out["id"])
    assert (tool.package_id, tool.package_version, tool.sha256) == (
        package.id,
        "1.0.0",
        package.sha256,
    )
    assert (tool.manifest, tool.required_config) == (package.manifest, ["api_key"])
    (version,) = await scene.rows(ToolPackageVersionTable)
    assert (version.tool_id, version.status, version.object_key) == (
        tool.id,
        "current",
        f"packages/{package.id}/1.0.0/{version.id}.agentpkg",
    )
    assert (version.permissions, version.permissions_sha256) == (
        package.permissions,
        package.permissions_sha256,
    )
    assert version.skill is not None
    assert version.installed_by == scene.user_id
    operations = {row.name: row for row in await scene.rows(ToolOperationTable)}
    assert {name: (row.review_status, row.side_effect) for name, row in operations.items()} == {
        "check_video": ("approved", False),
        "publish": ("approved", True),
    }
    (grant,) = await scene.rows(ResourceGrantTable)
    assert (grant.resource_id, grant.subject_type, grant.level) == (
        tool.id,
        "everyone",
        Level.USE,
    )
    (audit,) = await scene.audits(ACTION)
    assert (audit.resource_id, audit.resource_name, audit.outcome) == (
        tool.id,
        "视频发布",
        "success",
    )
    assert audit.summary["network"] == ["api.example.com"]
    (event,) = await scene.rows(OutboxEventTable)
    assert (event.topic, event.payload["tool_id"]) == ("toolhub.tool.changed", tool.id)
    assert scene.ports.archives.objects == {version.object_key: package.data}


# ---------------------------------------------------------------- 装不上


async def test_a_tampered_package_is_refused(scene: PackagePgScene) -> None:
    """改了一个字节：长度一样，sha256 对不上。"""
    package = function_package()
    await scene.publish(package)
    scene.ports.store.targets[package.target_path] = flip_byte(package.data)
    await _refused(scene, package, "PACKAGE_VERIFICATION_FAILED")


async def test_other_permissions_than_confirmed_are_refused(scene: PackagePgScene) -> None:
    """管理员确认的和目录里的不是同一份：页面打开以后目录变了。"""
    package = function_package(permissions={"network": ["api.example.com"]})
    confirmed = function_package()
    await scene.publish(package)
    await _refused(
        scene, package, "PERMISSIONS_CHANGED", permissions_sha256=confirmed.permissions_sha256
    )


async def test_a_catalog_that_understates_permissions_is_refused(scene: PackagePgScene) -> None:
    """确认的就是目录写的那份，平台按制品重算出来的不一样：是目录和包不一致，不用重新确认。"""
    package = function_package(permissions={"network": ["api.example.com"]})
    shown = function_package()
    row = package.version_row(
        risk=package.risk,
        permissions=shown.permissions,
        permissions_sha256=shown.permissions_sha256,
    )
    await scene.save(*catalog_rows(row))
    scene.ports.publish(package)
    await _refused(
        scene, package, "PACKAGE_MANIFEST_MISMATCH", permissions_sha256=shown.permissions_sha256
    )


async def test_a_withdrawn_version_is_refused(scene: PackagePgScene) -> None:
    package = function_package()
    await scene.save(*catalog_rows(package.version_row(status="withdrawn")))
    scene.ports.publish(package)
    await _refused(scene, package, "PACKAGE_NOT_INSTALLABLE")
    assert scene.ports.store.fetched == []


async def test_l3_is_refused_before_downloading(scene: PackagePgScene) -> None:
    package = function_package(permissions={"subprocess": True})
    assert package.risk == "L3"
    await scene.publish(package)
    await _refused(scene, package, "PACKAGE_ISOLATION_UNAVAILABLE")
    assert scene.ports.store.fetched == []


# ---------------------------------------------------------------- 写到一半失败


async def test_a_failed_archive_write_leaves_nothing(scene: PackagePgScene) -> None:
    package = function_package()
    await scene.publish(package)
    scene.ports.archives.save_failure = ArchiveUnavailableError("save_failed")

    response = await scene.install(package)

    assert (response.status_code, response.json()["code"]) == (503, "PACKAGE_ARCHIVE_NOT_SAVED")
    assert await scene.state() == NOTHING
    scene.ports.archives.save_failure = None
    assert (await scene.install(package)).status_code == 201


async def test_a_refused_commit_leaves_no_archive(scene: PackagePgScene) -> None:
    """几张表都写进去了，提交时数据库报错：事务回滚，写好的制品也删掉。"""
    package = function_package()
    await scene.publish(package)

    async with scene.refuse_commits():
        response = await scene.install(package)

    assert response.status_code == 500
    assert await scene.state() == NOTHING
    assert (await scene.install(package)).status_code == 201
    assert list(scene.ports.archives.objects) == await scene.archives(package)


async def test_a_failure_after_writing_the_tool_leaves_nothing(
    scene: PackagePgScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = function_package()
    await scene.publish(package)

    async def boom(*_: object) -> dict[str, Any]:
        raise RuntimeError("写默认授权时出错")

    monkeypatch.setattr(package_install, "grant_default_use", boom)
    response = await scene.install(package)

    assert response.status_code == 500
    assert await scene.state() == NOTHING


# ---------------------------------------------------------------- 同时发生


async def test_only_one_of_two_installs_at_once_succeeds(
    scene: PackagePgScene, pg_engine: AsyncEngine
) -> None:
    """两个请求都查过、下载好了，才轮流写。"""
    package = function_package()
    await scene.publish(package)

    async def gate(session: AsyncSession) -> None:
        await SqlPackageStore(session).lock_package(package.id)

    calls = [scene.install(package, name="甲"), scene.install(package, name="乙")]
    in_flight, responses = await race_behind(gate, scene.factory, pg_engine, calls)

    assert in_flight == 2
    assert sorted(response.status_code for response in responses) == [201, 409]
    (refused,) = [response for response in responses if response.status_code == 409]
    assert refused.json()["code"] == "PACKAGE_ALREADY_INSTALLED"
    state = await scene.state()
    assert (len(state.tools), state.versions) == (1, {"1.0.0": "current"})
    # 输的一方没有把赢的一方写好的制品删掉
    assert state.archives == await scene.archives(package)
    assert await scene.failures() == [(ACTION, "PACKAGE_ALREADY_INSTALLED")]


async def test_a_name_taken_while_installing(scene: PackagePgScene, pg_engine: AsyncEngine) -> None:
    """查重名的时候别人的还没提交：唯一约束兜底，写好的制品也删掉。"""
    package = function_package()
    await scene.publish(package)
    async with scene.factory() as other:
        other.add(make_tool(name=package.manifest["displayName"]))
        await other.flush()
        installing = asyncio.ensure_future(scene.install(package))
        assert await wait_for_lock_waiters(pg_engine, 1, installing) == 1
        await other.commit()
    response = await asyncio.wait_for(installing, RACE_TIMEOUT_SECONDS)

    assert (response.status_code, response.json()["code"]) == (409, "TOOL_NAME_DUPLICATE")
    state = await scene.state()
    assert (state.versions, state.grants, state.archives) == ({}, [], [])


async def test_a_version_revoked_while_installing(
    scene: PackagePgScene, pg_engine: AsyncEngine
) -> None:
    """同步改目录的事务还没提交：等它提交，再看一遍状态。"""
    package = function_package()
    await scene.publish(package)
    async with scene.factory() as sync:
        revoked = {"status": "revoked", "revoked_reason": "malicious", "revoked_at": utcnow()}
        await sync.execute(update(StorePackageVersionTable).values(**revoked))
        installing = asyncio.ensure_future(scene.install(package))
        assert await wait_for_lock_waiters(pg_engine, 1, installing) == 1
        await sync.commit()
    response = await asyncio.wait_for(installing, RACE_TIMEOUT_SECONDS)

    assert (response.status_code, response.json()["code"]) == (409, "PACKAGE_NOT_INSTALLABLE")
    assert await scene.state() == NOTHING


# ---------------------------------------------------------------- 幂等


async def test_a_repeated_request_installs_once(scene: PackagePgScene) -> None:
    package = function_package()
    await scene.publish(package)
    headers = {"Idempotency-Key": "install-0001"}

    first = await scene.install(package, headers=headers)
    before = await scene.state()
    second = await scene.install(package, headers=headers)

    assert (first.status_code, second.status_code) == (201, 201)
    assert second.json() == first.json()
    assert await scene.state() == before
    assert len(await scene.audits(ACTION)) == 1
    assert scene.ports.store.fetched == [package.target_path]
    other = await scene.install(package, headers={"Idempotency-Key": "install-0002"})
    assert other.json()["code"] == "PACKAGE_ALREADY_INSTALLED"
