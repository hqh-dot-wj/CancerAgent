"""同步仓库的签名索引和目录（docs/design/store-v1.md 6.2–6.4、14.2），真实 PostgreSQL。

- 成功：信任的元数据、目录、状态一起写回；没变的不重写；
- 失败：信任的元数据和目录原样不动，只写状态；审计只在失败的种类变了时记；
- 同一时间只有一次在跑；开始以后状态被别人改过的，结果作废；
- 换仓库要先 reset-trust。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import literal_column, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.utils import utcnow
from app.toolhub.repo.packages import SqlPackageStore
from app.toolhub.store_client.catalog import IndexRows, replace_catalog
from app.toolhub.store_client.reset import reset_trust
from app.toolhub.store_client.sync import SyncOutcome
from app.toolhub.store_tables import (
    StorePackageTable,
    StorePackageVersionTable,
    StoreTrustedMetadataTable,
)
from tests.helpers.agentpkg import flip_byte, function_package, png_icon, skill_package
from tests.helpers.pg_race import wait_for_lock_waiters
from tests.helpers.store_scene import StoreScene
from tests.helpers.tuf_repo import CATALOG, TIMESTAMP_FILE, Reply, TufRepo, serve_store

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

V1 = function_package("1.0.0", files={"README.md": "# 文本工具\n", "icon.png": png_icon()})
V2 = function_package("1.1.0")
SKILL = skill_package("0.3.0")
WAIT_SECONDS = 10


@pytest.fixture
async def scene(
    pg_session_factory: Factory, test_settings: Settings, tmp_path: Path
) -> AsyncIterator[StoreScene]:
    with serve_store() as store:
        yield StoreScene(store, store.settings(test_settings, tmp_path), pg_session_factory)


async def _contents(scene: StoreScene, *tables: type[Any]) -> list[list[tuple[Any, ...]]]:
    """几张表的全部内容；xmin 变了说明这一行重写过。"""
    result = []
    async with scene.factory() as session:
        for table in tables:
            stmt = select(literal_column("xmin::text"), table.__table__)
            rows = await session.execute(stmt.order_by(*table.__table__.primary_key.columns))
            result.append([tuple(row) for row in rows])
    return result


CATALOG_TABLES = (StorePackageTable, StorePackageVersionTable)
INDEX_TABLES = (StoreTrustedMetadataTable, *CATALOG_TABLES)


# ---------------------------------------------------------------- 成功


async def test_first_sync_writes_index_and_catalog(scene: StoreScene) -> None:
    scene.repo.publish(V1, V2, SKILL)
    scene.repo.withdraw(V2)
    before = utcnow()
    assert await scene.sync() == SyncOutcome.SUCCEEDED

    trusted = await scene.rows(StoreTrustedMetadataTable)
    assert {row.role: (row.version, row.body) for row in trusted} == {
        "root": (1, scene.repo.initial_root),
        "timestamp": (3, scene.repo.files[TIMESTAMP_FILE]),
        "snapshot": (3, scene.repo.files["metadata/3.snapshot.json"]),
        "targets": (3, scene.repo.files["metadata/3.targets.json"]),
    }
    state = await scene.state()
    assert (state.timestamp_version, state.snapshot_version, state.targets_version) == (3, 3, 3)
    assert state.last_attempt_at is not None and state.last_success_at is not None
    assert before <= state.last_attempt_at <= state.last_success_at
    assert state.expires_at is not None and state.expires_at > before + timedelta(hours=23)
    assert (state.consecutive_failures, state.last_error_code) == (0, None)
    assert scene.repo.target_file(CATALOG).split("/")[-1].startswith(str(state.catalog_sha256))

    packages = await scene.rows(StorePackageTable, StorePackageTable.id)
    assert [(row.id, row.type, row.latest_version) for row in packages] == [
        (SKILL.id, "skill", "0.3.0"),
        (V1.id, "function", "1.0.0"),
    ]
    versions = {
        (row.package_id, row.version): row for row in await scene.rows(StorePackageVersionTable)
    }
    listed = versions[(V1.id, "1.0.0")]
    assert (listed.status, listed.sha256, listed.length) == ("published", V1.sha256, V1.size)
    assert (listed.permissions, listed.permissions_sha256) == (
        V1.permissions,
        V1.permissions_sha256,
    )
    assert listed.icon_path == V1.sibling_target("icon.png")
    assert versions[(V2.id, "1.1.0")].status == "withdrawn"
    assert await scene.audits() == []  # 成功的不记：每个周期一次，只会淹没别的


async def test_unchanged_index_leaves_the_catalog_alone(scene: StoreScene) -> None:
    """只重签时不下载目录，也不重写目录；元数据的新版本照样记下。"""
    scene.repo.publish(V1)
    await scene.sync()
    before = await _contents(scene, *CATALOG_TABLES)
    scene.store.requests.clear()
    scene.repo.sign_timestamp()

    assert await scene.sync() == SyncOutcome.SUCCEEDED
    assert [path for path in scene.store.requests if path.startswith("targets/")] == []
    assert await _contents(scene, *CATALOG_TABLES) == before
    assert (await scene.state()).timestamp_version == 3


async def test_only_changed_rows_are_written(scene: StoreScene) -> None:
    """一个包有了变化，别的包的行不重写：正在安装它的事务锁着那一行，也不会被挡住。"""
    scene.repo.publish(V1, SKILL)
    await scene.sync()
    before = await _contents(scene, *CATALOG_TABLES)
    scene.repo.withdraw(V1)
    async with scene.factory() as installing:
        await SqlPackageStore(installing).lock_store_version(SKILL.id, SKILL.version)
        assert await asyncio.wait_for(scene.sync(), WAIT_SECONDS) == SyncOutcome.SUCCEEDED
    after = await _contents(scene, *CATALOG_TABLES)
    kept = [row for table in after for row in table if row in [r for t in before for r in t]]
    assert [row[1] for row in kept] == [SKILL.id, SKILL.id]


async def test_install_waiting_for_the_sync_sees_the_new_row(
    scene: StoreScene, pg_engine: AsyncEngine
) -> None:
    """安装等在目录那一行的锁上时，同步提交了撤回：等到的是撤回后的这一行，不是「没有这个版本」。"""
    scene.repo.publish(V1)
    await scene.sync()

    async def waiting() -> str | None:
        async with scene.factory() as session:
            row = await SqlPackageStore(session).lock_store_version(V1.id, V1.version)
            return row.status if row else None

    async with scene.factory() as writing:
        rows = [await writing.get_one(StorePackageVersionTable, (V1.id, V1.version))]
        same = {column.key: getattr(rows[0], column.key) for column in rows[0].__table__.columns}
        [package] = (await writing.execute(select(StorePackageTable.__table__))).mappings().all()
        changed = IndexRows([dict(package)], [same | {"status": "withdrawn"}])
        await replace_catalog(writing, changed)
        installing = asyncio.create_task(waiting())
        assert await wait_for_lock_waiters(pg_engine, 1, installing) == 1
        await writing.commit()
    assert await asyncio.wait_for(installing, WAIT_SECONDS) == "withdrawn"


async def test_changed_index_replaces_the_whole_catalog(scene: StoreScene) -> None:
    """目录里没有了的包跟着消失；吊销的版本留一行，状态是 revoked。"""
    scene.repo.publish(V1, SKILL)
    await scene.sync()
    scene.repo.publish(V2)
    scene.repo.revoke(SKILL, reason="policy", note="不符合上架要求")
    await scene.sync()

    [package] = await scene.rows(StorePackageTable)
    assert (package.id, package.latest_version) == (V1.id, "1.1.0")
    versions = {row.version: row for row in await scene.rows(StorePackageVersionTable)}
    assert {version: row.status for version, row in versions.items()} == {
        "1.0.0": "published",
        "1.1.0": "published",
        "0.3.0": "revoked",
    }
    revoked = versions["0.3.0"]
    assert (revoked.revoked_reason, revoked.revoked_note) == ("policy", "不符合上架要求")
    assert (revoked.sha256, revoked.permissions, revoked.published_at) == (SKILL.sha256, None, None)


async def test_root_rotation_is_remembered(scene: StoreScene) -> None:
    """跟到新的 root 以后存下来，下次从它接着往后找。"""
    await scene.sync()
    scene.repo.rotate_key("timestamp")
    assert await scene.sync() == SyncOutcome.SUCCEEDED
    roots = {row.role: row.version for row in await scene.rows(StoreTrustedMetadataTable)}
    assert roots["root"] == 2
    scene.store.requests.clear()
    assert await scene.sync() == SyncOutcome.SUCCEEDED
    assert scene.store.requests[0] == "metadata/3.root.json"


# ---------------------------------------------------------------- 要不要跑


async def test_disabled_store_is_never_contacted(scene: StoreScene) -> None:
    scene.settings = scene.settings.model_copy(update={"toolhub_store_enabled": False})
    assert await scene.sync() == SyncOutcome.DISABLED
    assert scene.store.requests == []


async def test_scheduled_sync_waits_for_the_period(scene: StoreScene) -> None:
    """beat 每分钟投递一次，离上次尝试不到一个周期的直接返回；留半分钟的余量，立即同步不等。"""
    assert await scene.sync(force=False) == SyncOutcome.SUCCEEDED
    scene.store.requests.clear()
    assert await scene.sync(force=False) == SyncOutcome.NOT_DUE
    assert scene.store.requests == []
    assert await scene.sync(force=True) == SyncOutcome.SUCCEEDED

    period = timedelta(minutes=scene.settings.toolhub_store_sync_minutes)
    await scene.set_state(last_attempt_at=utcnow() - period + timedelta(seconds=45))
    assert await scene.sync(force=False) == SyncOutcome.NOT_DUE
    await scene.set_state(last_attempt_at=utcnow() - period + timedelta(seconds=15))
    assert await scene.sync(force=False) == SyncOutcome.SUCCEEDED


async def test_only_one_sync_runs_at_a_time(scene: StoreScene) -> None:
    """一次卡在下载时，另一次马上返回，什么都不请求；跑完以后锁放开。"""
    scene.repo.publish(V1)
    scene.store.hold()
    running = asyncio.create_task(scene.sync())
    await scene.store.wait_held()
    assert await scene.sync() == SyncOutcome.BUSY
    assert await scene.sync() == SyncOutcome.BUSY
    assert len(scene.store.requests) == 1

    scene.store.resume()
    assert await asyncio.wait_for(running, WAIT_SECONDS) == SyncOutcome.SUCCEEDED
    assert await scene.sync() == SyncOutcome.SUCCEEDED


# ---------------------------------------------------------------- 失败


def _changed_timestamp(repo: TufRepo) -> None:
    repo.sign_timestamp()
    newest = repo.files[TIMESTAMP_FILE]
    repo.files[TIMESTAMP_FILE] = flip_byte(newest, len(newest) // 2)


def _changed_catalog(repo: TufRepo) -> None:
    repo.publish(V2)
    path = repo.target_file(CATALOG)
    repo.files[path] = flip_byte(repo.files[path], 40)


def _catalog(change: Callable[[dict[str, Any]], None]) -> Callable[[TufRepo], None]:
    def spoil(repo: TufRepo) -> None:
        repo.publish(V2)
        catalog = repo.catalog()
        change(catalog)
        repo.release(catalog=catalog)

    return spoil


def _new_permission(catalog: dict[str, Any]) -> None:
    catalog["packages"][0]["versions"][0]["permissions"]["filesystem"] = ["/data"]


def _duplicate(catalog: dict[str, Any]) -> None:
    catalog["packages"].append(catalog["packages"][0])


def _nul(catalog: dict[str, Any]) -> None:
    catalog["packages"][0]["summary"] = "统计\x00字数"


def _surrogate(catalog: dict[str, Any]) -> None:
    catalog["packages"][0]["displayName"] = "文本\ud800工具"


@pytest.mark.parametrize(
    ("spoil", "code"),
    [
        (_changed_catalog, "STORE_METADATA_INVALID"),
        (_changed_timestamp, "STORE_METADATA_INVALID"),
        (_catalog(_new_permission), "STORE_METADATA_INVALID"),
        (_catalog(_duplicate), "STORE_METADATA_INVALID"),
        (_catalog(_nul), "STORE_METADATA_INVALID"),
        (_catalog(_surrogate), "STORE_METADATA_INVALID"),
        (
            lambda repo: repo.sign_timestamp(expires=utcnow() - timedelta(hours=1)),
            "STORE_METADATA_EXPIRED",
        ),
    ],
    ids=[
        "changed-byte",
        "changed-timestamp",
        "unknown-permission",
        "duplicate",
        "nul",
        "surrogate",
        "expired",
    ],
)
async def test_bad_index_changes_nothing(
    scene: StoreScene, spoil: Callable[[TufRepo], None], code: str
) -> None:
    """签名不对、过期，或者签名对但内容不能用：信任的元数据和目录一行都不动，好了以后接着同步。"""
    scene.repo.publish(V1)
    await scene.sync()
    before, state = await _contents(scene, *INDEX_TABLES), await scene.state()
    good = dict(scene.repo.files)
    spoil(scene.repo)

    assert await scene.sync() == SyncOutcome.FAILED
    assert await _contents(scene, *INDEX_TABLES) == before
    failed = await scene.state()
    assert (failed.last_error_code, failed.consecutive_failures) == (code, 1)
    assert failed.last_attempt_at != state.last_attempt_at
    assert (failed.last_success_at, failed.expires_at, failed.timestamp_version) == (
        state.last_success_at,
        state.expires_at,
        state.timestamp_version,
    )

    scene.repo.files = good
    scene.repo.publish(SKILL)
    assert await scene.sync() == SyncOutcome.SUCCEEDED
    fixed = await scene.state()
    assert (fixed.last_error_code, fixed.last_error_message) == (None, None)
    assert fixed.consecutive_failures == 0


async def test_rolled_back_store_keeps_the_revocation(scene: StoreScene) -> None:
    """服务器换回吊销之前的那一版：不接受，已经同步到的吊销不会丢。"""
    scene.repo.publish(V1)
    earlier = dict(scene.repo.files)
    scene.repo.revoke(V1)
    await scene.sync()
    scene.repo.files = earlier

    assert await scene.sync() == SyncOutcome.FAILED
    state = await scene.state()
    assert state.last_error_code == "STORE_METADATA_INVALID"
    assert state.last_error_message == "签名元数据的版本号不对，可能被换成了旧版本"
    [version] = await scene.rows(StorePackageVersionTable)
    assert version.status == "revoked"


# ---------------------------------------------------------------- 报错和报警


async def test_failures_are_audited_when_the_cause_changes(scene: StoreScene) -> None:
    """连着失败只记第一次；失败的种类变了再记一次；说明里没有仓库的地址。"""
    scene.store.overrides[TIMESTAMP_FILE] = Reply(HTTPStatus.BAD_GATEWAY)
    for _ in range(3):
        assert await scene.sync() == SyncOutcome.FAILED
    state = await scene.state()
    assert (state.consecutive_failures, state.last_error_message) == (3, "仓库返回 HTTP 502")
    assert (state.last_success_at, state.expires_at) == (None, None)

    scene.store.overrides.clear()
    scene.repo.sign_timestamp(expires=utcnow() - timedelta(hours=1))
    await scene.sync()
    scene.repo.sign_timestamp()
    await scene.sync()
    scene.store.overrides[TIMESTAMP_FILE] = Reply(HTTPStatus.BAD_GATEWAY)
    await scene.sync()

    rows = await scene.audits()
    assert [(row.action, row.outcome, row.error_code) for row in rows] == [
        ("toolhub.store.sync", "failure", "STORE_UNREACHABLE"),
        ("toolhub.store.sync", "failure", "STORE_METADATA_EXPIRED"),
        ("toolhub.store.sync", "failure", "STORE_UNREACHABLE"),
    ]
    assert {(row.actor_type, row.actor_id, row.category) for row in rows} == {
        ("system", None, "toolhub")
    }
    assert "127.0.0.1" not in str([row.summary for row in rows])


async def test_unreachable_store(scene: StoreScene) -> None:
    await scene.sync()
    scene.store.close()
    assert await scene.sync() == SyncOutcome.FAILED
    state = await scene.state()
    assert (state.last_error_code, state.last_error_message) == ("STORE_UNREACHABLE", "连不上仓库")


async def test_address_outside_the_rules_counts_as_unreachable(scene: StoreScene) -> None:
    """没开 ALLOW_PRIVATE_EGRESS_IN_DEV 时，本机的仓库连不得。"""
    scene.settings = scene.settings.model_copy(update={"allow_private_egress_in_dev": False})
    assert await scene.sync() == SyncOutcome.FAILED
    state = await scene.state()
    assert state.last_error_code == "STORE_UNREACHABLE"
    assert str(state.last_error_message).startswith("仓库的地址不能访问：")
    assert scene.store.requests == []


async def test_long_outage_raises_one_alarm(scene: StoreScene) -> None:
    """一天没同步成功记一条 stale，之后不重复；恢复时记一条 recovered。"""
    await scene.sync()
    scene.store.overrides[TIMESTAMP_FILE] = Reply(HTTPStatus.BAD_GATEWAY)
    await scene.set_state(last_success_at=utcnow() - timedelta(hours=23, minutes=50))
    await scene.sync()
    assert (await scene.state()).stale_since is None

    await scene.set_state(last_success_at=utcnow() - timedelta(hours=24, minutes=1))
    for _ in range(2):
        await scene.sync()
    assert (await scene.state()).stale_since is not None

    scene.store.overrides.clear()
    await scene.sync()
    assert (await scene.state()).stale_since is None
    rows = [(row.action, row.outcome, row.error_code) for row in await scene.audits()]
    assert rows == [
        ("toolhub.store.sync", "failure", "STORE_UNREACHABLE"),
        ("toolhub.store.stale", "failure", "STORE_UNREACHABLE"),
        ("toolhub.store.recovered", "success", None),
    ]


async def test_store_that_never_answered_also_raises_the_alarm(scene: StoreScene) -> None:
    """从没成功过的按失败次数乘周期估：周期 10 分钟，24 小时是 144 次。"""
    scene.store.overrides[TIMESTAMP_FILE] = Reply(HTTPStatus.BAD_GATEWAY)
    await scene.sync()
    await scene.set_state(consecutive_failures=142)
    await scene.sync()
    assert (await scene.state()).stale_since is None
    await scene.sync()
    assert (await scene.state()).stale_since is not None


# ---------------------------------------------------------------- 中途被改


async def test_result_is_dropped_when_the_state_moved_on(scene: StoreScene) -> None:
    """下载期间别的同步写过状态（锁过期了）：这次的结果作废，成功和失败都不写。"""
    await scene.sync()
    scene.repo.publish(V1)
    for reply in (None, Reply(HTTPStatus.BAD_GATEWAY)):
        scene.store.overrides = {} if reply is None else {TIMESTAMP_FILE: reply}
        scene.store.hold()
        running = asyncio.create_task(scene.sync())
        await scene.store.wait_held()
        await scene.set_state(last_attempt_at=utcnow())
        expected = await scene.state()
        scene.store.resume()

        assert await asyncio.wait_for(running, WAIT_SECONDS) == SyncOutcome.BUSY
        state = await scene.state()
        assert (state.last_attempt_at, state.last_success_at, state.last_error_code) == (
            expected.last_attempt_at,
            expected.last_success_at,
            None,
        )
        assert await scene.rows(StorePackageTable) == []


# ---------------------------------------------------------------- reset-trust


async def test_reset_trust_lets_the_platform_move_to_another_store(
    scene: StoreScene, test_settings: Settings, tmp_path: Path
) -> None:
    """换仓库：root 不同，直接换地址同步不了；清掉信任以后才行。清掉时目录保留，马上可以同步。"""
    scene.repo.publish(V1)
    await scene.sync()
    with serve_store() as other:
        other.repo.publish(SKILL)
        moved = StoreScene(other, other.settings(test_settings, tmp_path), scene.factory)
        assert await moved.sync() == SyncOutcome.FAILED
        assert (await moved.state()).last_error_code == "STORE_METADATA_INVALID"

        await reset_trust(scene.factory)
        state = await moved.state()
        assert await moved.rows(StoreTrustedMetadataTable) == []
        assert [row.id for row in await moved.rows(StorePackageTable)] == [V1.id]
        assert (state.timestamp_version, state.expires_at, state.catalog_sha256) == (
            None,
            None,
            None,
        )

        assert await moved.sync(force=False) == SyncOutcome.SUCCEEDED  # 不等周期
        assert [row.id for row in await moved.rows(StorePackageTable)] == [SKILL.id]
    [reset] = [row for row in await moved.audits() if row.action == "toolhub.store.reset_trust"]
    assert (reset.actor_type, reset.summary) == (
        "system",
        {"timestamp_version": 2, "snapshot_version": 2, "targets_version": 2},
    )


async def test_reset_trust_during_a_sync_wins(scene: StoreScene) -> None:
    """清掉信任时正好有一次同步在跑：它的结果作废，不会把旧的信任写回来。"""
    await scene.sync()
    scene.store.hold()
    running = asyncio.create_task(scene.sync())
    await scene.store.wait_held()
    await reset_trust(scene.factory)
    scene.store.resume()
    assert await asyncio.wait_for(running, WAIT_SECONDS) == SyncOutcome.BUSY
    assert await scene.rows(StoreTrustedMetadataTable) == []


async def test_reset_trust_before_the_first_sync(scene: StoreScene) -> None:
    await reset_trust(scene.factory)
    assert await scene.sync() == SyncOutcome.SUCCEEDED
