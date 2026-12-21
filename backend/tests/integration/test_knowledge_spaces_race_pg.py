"""换模型的并发（真实 PostgreSQL）：迁移全程持续上传、删除文档，服务空间一直完整；切换等在途写入
提交后再判断完整性；并发发起只有一个成功；切换与取消互斥；回填认领只有一个拿到租约。

真正同时在途的用 tests/helpers/pg_race.py 的闸门：先占住锁，等调用都卡在锁上再开闸。
"""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AppError
from app.knowledge.enums import MigrationStatus
from app.knowledge.spaces import backfill, service
from app.knowledge.spaces.state import BACKFILL_STATUSES
from app.knowledge.tables import KnowledgeBaseTable, SpaceMigrationTable
from app.knowledge.vectors import ensure_space_partition
from tests.helpers.knowledge_spaces_support import (
    NEW_SPACE,
    OLD_SPACE,
    OTHER_SPACE,
    SpacesHarness,
    base_state,
    delete_document,
    layout_of,
    load_migration,
    missing_in,
    seed_served_library,
    spaces_hub,
    stage_document,
    vector_count,
    write_document,
)
from tests.helpers.pg_race import race_behind, wait_for_lock_waiters

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

MAX_CHURN_ROUNDS = 300
CHURN_AFTER_SWITCH = 3
MAX_SWITCH_ATTEMPTS = 5


@pytest.fixture
def harness(pg_session_factory: Factory, test_settings: Settings) -> SpacesHarness:
    return SpacesHarness(pg_session_factory, test_settings, spaces_hub())


def lock_kb(kb_id: uuid.UUID) -> Callable[[AsyncSession], Awaitable[None]]:
    async def gate(session: AsyncSession) -> None:
        stmt = select(KnowledgeBaseTable.id).where(KnowledgeBaseTable.id == kb_id)
        await session.execute(stmt.with_for_update())

    return gate


def lock_migration(migration_id: uuid.UUID) -> Callable[[AsyncSession], Awaitable[None]]:
    async def gate(session: AsyncSession) -> None:
        stmt = select(SpaceMigrationTable.id).where(SpaceMigrationTable.id == migration_id)
        await session.execute(stmt.with_for_update())

    return gate


async def ready_migration(harness: SpacesHarness) -> tuple[uuid.UUID, uuid.UUID]:
    kb_id = await seed_served_library(harness.factory, harness.hub)
    migration_id = await harness.start(kb_id)
    await harness.drive()
    return kb_id, migration_id


# ---------------------------------------------------------------- 持续写入


class Churn:
    """后台持续上传、删除文档；每次写完都检查服务空间：在服务的分块一条都不缺。"""

    def __init__(self, harness: SpacesHarness, kb_id: uuid.UUID) -> None:
        self.harness = harness
        self.kb_id = kb_id
        self.stop = asyncio.Event()
        self.stats: Counter[str] = Counter()
        self.problems: list[str] = []
        self._target: int | None = None
        self._reached = asyncio.Event()

    async def more_writes(self, count: int) -> None:
        """等后台再写 count 篇。"""
        self._target = self.stats["writes"] + count
        await self._reached.wait()

    def _wrote(self) -> None:
        self.stats["writes"] += 1
        if self._target is not None and self.stats["writes"] >= self._target:
            self._reached.set()

    async def check_serving(self) -> None:
        factory = self.harness.factory
        serving = (await base_state(factory, self.kb_id)).space_id
        missing = await missing_in(factory, self.kb_id, serving)
        if missing:
            self.problems.append(f"服务空间 {serving} 缺 {missing} 条向量")
        if not await vector_count(factory, self.kb_id, serving):
            self.problems.append(f"服务空间 {serving} 没有向量")
        self.stats["checks"] += 1

    async def run(self) -> None:
        added: list[uuid.UUID] = []
        harness = self.harness
        for round_no in range(MAX_CHURN_ROUNDS):
            if self.stop.is_set():
                return
            contents = [f"持续上传第{round_no}篇第{part}段" for part in range(2)]
            added.append(await write_document(harness.factory, harness.hub, self.kb_id, contents))
            self._wrote()
            if len(added) > 2:
                await delete_document(harness.factory, added.pop(0))
                self.stats["deletes"] += 1
            await self.check_serving()
        self.problems.append("持续写入跑满了轮数，迁移没有按时完成")


async def test_ingest_and_deletes_during_migration_keep_serving_complete(
    harness: SpacesHarness,
) -> None:
    kb_id = await seed_served_library(harness.factory, harness.hub, documents=3)
    churn = Churn(harness, kb_id)
    churner = asyncio.create_task(churn.run())
    try:
        migration_id = await harness.start(kb_id)
        writes_at_start = churn.stats["writes"]
        result = None
        for _ in range(MAX_SWITCH_ATTEMPTS):
            await harness.drive(between=churn.check_serving)
            result = await harness.switch(kb_id, migration_id)
            if result.rejection is None:
                break
        writes_at_switch = churn.stats["writes"]
        async with asyncio.timeout(30):
            await churn.more_writes(CHURN_AFTER_SWITCH)
    finally:
        churn.stop.set()
        await churner

    assert churn.problems == []
    assert result is not None and result.rejection is None
    assert writes_at_switch > writes_at_start  # 回填、校验期间确实有写入
    assert churn.stats["deletes"] > 0
    state = await base_state(harness.factory, kb_id)
    assert (state.space_id, state.previous_space_id) == (NEW_SPACE, OLD_SPACE)
    # 切换之后旧空间仍在写集合里（保留期），两边都完整
    assert await missing_in(harness.factory, kb_id, NEW_SPACE) == 0
    assert await missing_in(harness.factory, kb_id, OLD_SPACE) == 0


# ---------------------------------------------------------------- 切换等在途写入


@pytest.mark.parametrize(("spaces", "switched"), [(None, True), ([OLD_SPACE], False)])
async def test_switch_waits_for_inflight_writer(
    harness: SpacesHarness, pg_engine: AsyncEngine, spaces: list[int] | None, switched: bool
) -> None:
    """写入事务持有知识库共享锁时切换要等；等到之后用新快照判断完整性，写入的缺口挡得住切换。"""
    kb_id, migration_id = await ready_migration(harness)
    async with harness.factory() as writer:
        await stage_document(writer, harness.hub, kb_id, ["在途的一段"], only_spaces=spaces)
        switching = asyncio.ensure_future(harness.switch(kb_id, migration_id))
        assert await wait_for_lock_waiters(pg_engine, 1, switching) == 1
        assert not switching.done()
        await writer.commit()
    result = await asyncio.wait_for(switching, 10)

    assert (result.rejection is None) is switched
    status = (await load_migration(harness.factory, migration_id)).status
    serving = (await base_state(harness.factory, kb_id)).space_id
    if switched:
        assert (status, serving) == (MigrationStatus.SWITCHED, NEW_SPACE)
        assert await missing_in(harness.factory, kb_id, NEW_SPACE) == 0
    else:
        assert result.rejection is not None
        assert result.rejection.code == "SPACE_MIGRATION_INCOMPLETE"
        assert (status, serving) == (MigrationStatus.BACKFILLING, OLD_SPACE)


# ---------------------------------------------------------------- 互斥


async def outcome_of(call: Awaitable[object]) -> object:
    try:
        return await call
    except AppError as exc:
        return exc.code


async def test_concurrent_starts_only_one_wins(
    harness: SpacesHarness, pg_engine: AsyncEngine
) -> None:
    kb_id = await seed_served_library(harness.factory, harness.hub)
    async with harness.factory() as session:
        await ensure_space_partition(session, layout_of(harness.hub, OTHER_SPACE))
        await session.commit()
    calls = [
        outcome_of(harness.start(kb_id, to_space=NEW_SPACE)),
        outcome_of(harness.start(kb_id, to_space=OTHER_SPACE)),
    ]

    in_flight, results = await race_behind(lock_kb(kb_id), harness.factory, pg_engine, calls)

    assert in_flight == len(calls)
    winners = [result for result in results if isinstance(result, uuid.UUID)]
    assert len(winners) == 1
    assert [result for result in results if not isinstance(result, uuid.UUID)] == [
        "SPACE_MIGRATION_ACTIVE"
    ]
    winner = await load_migration(harness.factory, winners[0])
    assert (await base_state(harness.factory, kb_id)).pending_space_id == winner.to_space_id
    async with harness.factory() as session:
        stmt = select(SpaceMigrationTable.id).where(SpaceMigrationTable.kb_id == kb_id)
        assert len((await session.execute(stmt)).all()) == 1


async def test_switch_and_cancel_are_exclusive(
    harness: SpacesHarness, pg_engine: AsyncEngine
) -> None:
    kb_id, migration_id = await ready_migration(harness)

    async def switch() -> object:
        result = await harness.switch(kb_id, migration_id)
        return result.migration.status

    async def cancel() -> object:
        migration = await harness.act(service.cancel_migration, kb_id, migration_id)
        return migration.status

    calls = [outcome_of(switch()), outcome_of(cancel())]
    in_flight, results = await race_behind(lock_kb(kb_id), harness.factory, pg_engine, calls)

    assert in_flight == len(calls)
    assert "SPACE_MIGRATION_STATE" in results
    final = await load_migration(harness.factory, migration_id)
    state = await base_state(harness.factory, kb_id)
    if final.status == MigrationStatus.SWITCHED:
        assert results == [MigrationStatus.SWITCHED.value, "SPACE_MIGRATION_STATE"]
        assert (state.space_id, state.pending_space_id) == (NEW_SPACE, None)
    else:
        assert results == ["SPACE_MIGRATION_STATE", MigrationStatus.CANCELED.value]
        assert (state.space_id, state.pending_space_id) == (OLD_SPACE, None)


async def test_concurrent_backfill_claims_get_one_lease(
    harness: SpacesHarness, pg_engine: AsyncEngine
) -> None:
    kb_id = await seed_served_library(harness.factory, harness.hub)
    migration_id = await harness.start(kb_id)
    status = MigrationStatus.BACKFILLING
    calls = [
        backfill.claim(harness.ctx, migration_id, statuses=BACKFILL_STATUSES, status=status)
        for _ in range(2)
    ]

    in_flight, leases = await race_behind(
        lock_migration(migration_id), harness.factory, pg_engine, calls
    )

    assert in_flight == len(calls)
    assert sum(lease is not None for lease in leases) == 1
    migration = await load_migration(harness.factory, migration_id)
    assert migration.status == MigrationStatus.BACKFILLING
    assert migration.lease_token in {lease.token for lease in leases if lease is not None}
