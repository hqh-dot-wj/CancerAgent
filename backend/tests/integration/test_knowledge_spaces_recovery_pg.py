"""换模型的兜底（真实 PostgreSQL）：校验重跑有上限（评测器一直抛异常、进程中途崩掉都算），以及巡检
给已结束迁移留下的残留向量补投清理：冷却期内不重投、写集合里的空间绝不碰、清理还在跑时不重投。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.knowledge import task_names
from app.knowledge.enums import MigrationStatus
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.spaces import maintenance, service, verify
from app.knowledge.spaces.verify import (
    ATTEMPTS_KEY,
    EVAL_FAILED_CODE,
    VERIFY_MAX_ATTEMPTS,
    VERIFY_RETRY_SECONDS,
    EvalComparison,
    EvalTarget,
    VerifyOutcome,
)
from tests.helpers.knowledge_spaces_support import (
    NEW_SPACE,
    OLD_SPACE,
    FakeEvaluator,
    SpacesHarness,
    base_state,
    load_migration,
    seed_served_library,
    set_migration,
    spaces_hub,
    vector_count,
    write_document,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

VERIFY = task_names.VERIFY_SPACE_MIGRATION
PURGE = task_names.PURGE_SPACE_VECTORS
LONG_AGO = timedelta(hours=1)


@pytest.fixture
def harness(pg_session_factory: Factory, test_settings: Settings) -> SpacesHarness:
    return SpacesHarness(pg_session_factory, test_settings, spaces_hub())


async def until_verifying(harness: SpacesHarness) -> tuple[uuid.UUID, uuid.UUID]:
    """发起并回填到投递校验为止，校验任务留在队列里。"""
    kb_id = await seed_served_library(harness.factory, harness.hub)
    migration_id = await harness.start(kb_id)
    while harness.queue.names() != [VERIFY]:
        await harness.drive_one()
    return kb_id, migration_id


async def age(harness: SpacesHarness, migration_id: uuid.UUID) -> None:
    """把迁移行的 updated_at 拨回过去：越过巡检的冷却期。"""
    await set_migration(harness.factory, migration_id, updated_at=datetime.now(UTC) - LONG_AGO)


# ---------------------------------------------------------------- 校验重跑的上限


@dataclass
class BrokenEvaluator:
    calls: int = 0

    async def __call__(
        self, ctx: KnowledgeWorkerContext, eval_target: EvalTarget
    ) -> EvalComparison | None:
        self.calls += 1
        raise TimeoutError


async def test_eval_errors_retry_then_fail_and_retry_recovers(harness: SpacesHarness) -> None:
    kb_id, migration_id = await until_verifying(harness)
    broken = BrokenEvaluator()

    outcomes = []
    for attempt in range(1, VERIFY_MAX_ATTEMPTS + 1):
        outcomes.append(await harness.drive_one(evaluator=broken))
        if attempt < VERIFY_MAX_ATTEMPTS:
            [resent] = harness.queue.sent
            assert resent.name == VERIFY and resent.countdown == VERIFY_RETRY_SECONDS * attempt
            current = await load_migration(harness.factory, migration_id)
            assert current.status == MigrationStatus.VERIFYING
            assert current.eval_report == {ATTEMPTS_KEY: attempt, "last_error": "TimeoutError"}

    assert outcomes == [VerifyOutcome.RETRYING] * (VERIFY_MAX_ATTEMPTS - 1) + [VerifyOutcome.FAILED]
    assert broken.calls == VERIFY_MAX_ATTEMPTS
    assert harness.queue.sent == []  # 用完之后不再重投
    failed = await load_migration(harness.factory, migration_id)
    assert failed.status == MigrationStatus.FAILED
    assert failed.error_code == EVAL_FAILED_CODE
    assert failed.error_detail is not None and "TimeoutError" in failed.error_detail
    assert failed.lease_token is None

    await harness.act(service.retry_migration, kb_id, migration_id)
    await harness.drive(evaluator=FakeEvaluator())
    ready = await load_migration(harness.factory, migration_id)
    assert ready.status == MigrationStatus.READY and ready.eval_passed is True
    assert ready.eval_report is not None and ATTEMPTS_KEY not in ready.eval_report


async def test_crashed_attempts_count_too(harness: SpacesHarness) -> None:
    """评测途中进程崩掉不会走到异常处理：认领时计数，巡检补投的那几次也算，超过上限直接 failed。"""
    _, migration_id = await until_verifying(harness)
    harness.queue.take()
    await set_migration(
        harness.factory, migration_id, eval_report={ATTEMPTS_KEY: VERIFY_MAX_ATTEMPTS}
    )
    evaluator = FakeEvaluator()

    outcome = await verify.run_verify(harness.ctx, migration_id, evaluator=evaluator)

    assert outcome is VerifyOutcome.FAILED
    assert evaluator.calls == []
    failed = await load_migration(harness.factory, migration_id)
    assert (failed.status, failed.error_code) == (MigrationStatus.FAILED, EVAL_FAILED_CODE)


async def test_new_verify_round_resets_attempts(harness: SpacesHarness) -> None:
    """计数只属于一轮校验：回到回填再进校验时清零，不会带着上一轮的次数提前放弃。"""
    kb_id, migration_id = await until_verifying(harness)
    assert await harness.drive_one(evaluator=BrokenEvaluator()) == VerifyOutcome.RETRYING
    # 下一次校验发现缺口（第 2 次尝试）→ 回到回填
    await write_document(
        harness.factory, harness.hub, kb_id, ["漏写的一段"], only_spaces=[OLD_SPACE]
    )
    assert await harness.drive_one() == VerifyOutcome.INCOMPLETE
    assert (await load_migration(harness.factory, migration_id)).eval_report == {ATTEMPTS_KEY: 2}

    while harness.queue.names() != [VERIFY]:
        await harness.drive_one()
    entered = await load_migration(harness.factory, migration_id)
    assert entered.status == MigrationStatus.VERIFYING and entered.eval_report is None
    await harness.drive(evaluator=FakeEvaluator())
    assert (await load_migration(harness.factory, migration_id)).status == MigrationStatus.READY


# ---------------------------------------------------------------- 残留向量的清理兜底


async def test_lost_cancel_purge_is_resent_after_cooldown(harness: SpacesHarness) -> None:
    kb_id = await seed_served_library(harness.factory, harness.hub)
    migration_id = await harness.start(kb_id)
    await harness.drive()
    harness.queue.fail = True  # 取消时 broker 不通：清理任务丢了
    await harness.act(service.cancel_migration, kb_id, migration_id)
    harness.queue.fail = False
    assert await vector_count(harness.factory, kb_id, NEW_SPACE) == 6

    fresh = await maintenance.reconcile_space_migrations(harness.ctx)
    assert fresh.purges_resent == 0  # 刚取消，还在冷却期：原来的清理可能正在跑
    await age(harness, migration_id)
    report = await maintenance.reconcile_space_migrations(harness.ctx)

    assert report.purges_resent == 1
    assert [(task.name, task.args) for task in harness.queue.sent] == [
        (PURGE, (str(kb_id), NEW_SPACE))
    ]
    assert (await maintenance.reconcile_space_migrations(harness.ctx)).purges_resent == 0
    await harness.drive()
    assert await vector_count(harness.factory, kb_id, NEW_SPACE) == 0
    assert await vector_count(harness.factory, kb_id, OLD_SPACE) == 6
    await age(harness, migration_id)
    assert (await maintenance.reconcile_space_migrations(harness.ctx)).purges_resent == 0


async def test_lost_retire_purge_never_touches_serving_space(harness: SpacesHarness) -> None:
    kb_id = await seed_served_library(harness.factory, harness.hub)
    migration_id = await harness.start(kb_id)
    await harness.drive()
    await harness.switch(kb_id, migration_id)
    harness.queue.fail = True
    await harness.act(service.retire_migration, kb_id, migration_id)
    harness.queue.fail = False
    await age(harness, migration_id)

    report = await maintenance.reconcile_space_migrations(harness.ctx)

    # 迁移的两侧都还有向量，但新空间正在服务：只补投旧空间
    assert report.purges_resent == 1
    assert [task.args for task in harness.queue.sent] == [(str(kb_id), OLD_SPACE)]
    await harness.drive()
    assert await vector_count(harness.factory, kb_id, OLD_SPACE) == 0
    assert await vector_count(harness.factory, kb_id, NEW_SPACE) == 6
    assert (await base_state(harness.factory, kb_id)).space_id == NEW_SPACE


async def test_spaces_back_in_write_set_are_left_alone(harness: SpacesHarness) -> None:
    """取消之后又发起了同一个目标空间：旧迁移记录里的空间重新进了写集合，残留向量要留给回填复用。"""
    kb_id = await seed_served_library(harness.factory, harness.hub)
    canceled = await harness.start(kb_id)
    await harness.drive()
    harness.queue.fail = True
    await harness.act(service.cancel_migration, kb_id, canceled)
    harness.queue.fail = False
    await harness.start(kb_id)
    harness.queue.take()
    await age(harness, canceled)

    report = await maintenance.reconcile_space_migrations(harness.ctx)

    assert report.purges_resent == 0
    assert PURGE not in harness.queue.names()
    assert await vector_count(harness.factory, kb_id, NEW_SPACE) == 6
    assert (await base_state(harness.factory, kb_id)).pending_space_id == NEW_SPACE


async def test_running_purge_holds_off_resend(
    harness: SpacesHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """清理没删完、重新投递自己时刷新迁移行的 updated_at：巡检看到它还在跑，不再补投一条。"""
    monkeypatch.setattr(maintenance, "PURGE_BATCH_SIZE", 2)
    monkeypatch.setattr(maintenance, "PURGE_BATCHES_PER_TASK", 1)
    kb_id = await seed_served_library(harness.factory, harness.hub)
    migration_id = await harness.start(kb_id)
    await harness.drive()
    await harness.act(service.cancel_migration, kb_id, migration_id)
    await age(harness, migration_id)

    await harness.drive_one()  # 删掉一批，没删完：重新投递自己
    assert harness.queue.names() == [PURGE]
    report = await maintenance.reconcile_space_migrations(harness.ctx)

    assert report.purges_resent == 0
    assert harness.queue.names() == [PURGE]
    await harness.drive()
    assert await vector_count(harness.factory, kb_id, NEW_SPACE) == 0
