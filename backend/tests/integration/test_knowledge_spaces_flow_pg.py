"""换模型的 worker 流程（真实 PostgreSQL + pgvector）：回填分页与补扫、校验、自动切换、向量化失败与
重试、取消时在途写入落空、分批清理、巡检补投与到期退役。

任务不走 Celery：直接调阶段函数，任务之间靠 RecordingTaskQueue 传递
（tests/helpers/knowledge_spaces_support.py）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AppError
from app.knowledge import task_names
from app.knowledge.enums import DocumentStatus, MigrationStatus
from app.knowledge.ports import ModelHubPort
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.spaces import backfill, maintenance, service
from app.knowledge.spaces.backfill import BackfillOutcome
from app.knowledge.spaces.verify import EvalTarget, VerifyOutcome
from app.knowledge.tables import KnowledgeBaseTable
from app.model_hub.domain import (
    EmbedInputKind,
    EmbedRequest,
    EmbedResponse,
    ModelGatewayError,
    UsagePurpose,
)
from app.model_hub.schemas import EmbeddingSpaceOut
from tests.helpers.knowledge_fakes import FakeModelHub, FakeObjectStorage
from tests.helpers.knowledge_seed import SEED_OWNER_ID, seed_chunks, seed_document
from tests.helpers.knowledge_spaces_support import (
    NEW_SPACE,
    NO_RETRY_DELAYS,
    OLD_SPACE,
    FakeEvaluator,
    SpacesHarness,
    base_state,
    load_migration,
    missing_in,
    seed_served_library,
    set_migration,
    spaces_hub,
    vector_count,
    write_document,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

EMBED = task_names.EMBED_BACKFILL_BATCH
VERIFY = task_names.VERIFY_SPACE_MIGRATION
PURGE = task_names.PURGE_SPACE_VECTORS


@pytest.fixture
def harness(pg_session_factory: Factory, test_settings: Settings) -> SpacesHarness:
    return SpacesHarness(pg_session_factory, test_settings, spaces_hub())


def new_space_calls(hub: FakeModelHub) -> list[EmbedRequest]:
    return [call for call in hub.embed_calls if call.space_id == NEW_SPACE]


async def ready_migration(harness: SpacesHarness, **library: int) -> tuple[uuid.UUID, uuid.UUID]:
    kb_id = await seed_served_library(harness.factory, harness.hub, **library)
    migration_id = await harness.start(kb_id)
    await harness.drive()
    assert (await load_migration(harness.factory, migration_id)).status == MigrationStatus.READY
    return kb_id, migration_id


# ---------------------------------------------------------------- 回填


async def test_backfill_pages_then_sweeps_then_verifies(
    harness: SpacesHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backfill, "BACKFILL_PAGE_SIZE", 2)
    monkeypatch.setattr(backfill, "EMBED_BATCH_SIZE", 1)
    kb_id = await seed_served_library(harness.factory, harness.hub, documents=1, chunks=5)
    migration_id = await harness.start(kb_id)

    started = await load_migration(harness.factory, migration_id)
    assert started.status == MigrationStatus.PREPARING
    assert started.total_chunks == 5
    assert (await base_state(harness.factory, kb_id)).pending_space_id == NEW_SPACE
    assert harness.queue.names() == [EMBED]
    assert started.backfill_started_at is None

    # 第一页认领时记下进入回填的时间，之后的页不再改（速率按它算）
    assert await harness.drive_one() == BackfillOutcome.CONTINUE
    first_page = await load_migration(harness.factory, migration_id)
    assert first_page.backfill_started_at is not None
    trail = await harness.drive()
    assert trail == [
        (EMBED, BackfillOutcome.CONTINUE),
        (EMBED, BackfillOutcome.SWEEP),  # 跨页的一轮写过东西：再补扫一轮
        (EMBED, BackfillOutcome.VERIFY),  # 新一轮从头扫到尾没写任何东西
        (VERIFY, VerifyOutcome.READY),
    ]
    migration = await load_migration(harness.factory, migration_id)
    assert migration.status == MigrationStatus.READY
    assert migration.backfill_started_at == first_page.backfill_started_at
    assert (migration.done_chunks, migration.total_chunks, migration.sweep_round) == (5, 5, 1)
    assert migration.lease_token is None and migration.lease_until is None
    assert migration.eval_passed is None and migration.eval_report is None
    assert await missing_in(harness.factory, kb_id, NEW_SPACE) == 0
    calls = new_space_calls(harness.hub)
    assert [len(call.texts) for call in calls] == [1] * 5
    assert {call.input_kind for call in calls} == {EmbedInputKind.DOCUMENT}
    assert {call.attribution.user_id for call in calls} == {SEED_OWNER_ID}
    # 回填记在换模型名下、带上库；每批一个分块，都来自同一个文档，也带上文档
    assert {call.attribution.purpose for call in calls} == {UsagePurpose.SPACE_BACKFILL}
    assert {call.attribution.kb_id for call in calls} == {str(kb_id)}
    assert len({call.attribution.document_id for call in calls}) == 1
    assert None not in {call.attribution.document_id for call in calls}


async def test_unserved_chunks_do_not_block_switch(harness: SpacesHarness) -> None:
    """首次入库就失败的文档、入库中的新版本、删除中的文档：都不回填，也不挡切换。"""
    kb_id = await seed_served_library(harness.factory, harness.hub, documents=1, chunks=2)
    async with harness.factory() as session:
        base = await session.get(KnowledgeBaseTable, kb_id)
        assert base is not None
        never_ready = await seed_document(
            session, base, name="首次失败.txt", status=DocumentStatus.FAILED, active_version=None
        )
        await seed_chunks(session, never_ready, ["从没就绪过的正文"], doc_version=1)
        rebuilding = await seed_document(session, base, name="重建中.txt")
        await seed_chunks(session, rebuilding, ["旧版本正文"])
        await seed_chunks(session, rebuilding, ["重建中的新版本"], doc_version=2)
        deleting = await seed_document(
            session, base, name="删除中.txt", status=DocumentStatus.DELETING
        )
        await seed_chunks(session, deleting, ["要删的正文"])
        await session.commit()
    # 旧版本正文在服务、旧空间里却没有向量：它要回填；其余三条都不该碰
    migration_id = await harness.start(kb_id)
    assert (await load_migration(harness.factory, migration_id)).total_chunks == 3

    await harness.drive()
    result = await harness.switch(kb_id, migration_id)

    assert result.rejection is None
    assert result.migration.status == MigrationStatus.SWITCHED
    assert (await base_state(harness.factory, kb_id)).space_id == NEW_SPACE
    embedded = {text for call in new_space_calls(harness.hub) for text in call.texts}
    for skipped in ("从没就绪过的正文", "重建中的新版本", "要删的正文"):
        assert not any(skipped in text for text in embedded)
    assert any("旧版本正文" in text for text in embedded)


# ---------------------------------------------------------------- 校验与自动切换


async def test_auto_switch_after_passing_eval(harness: SpacesHarness) -> None:
    kb_id = await seed_served_library(harness.factory, harness.hub)
    migration_id = await harness.start(kb_id, auto_switch=True)
    evaluator = FakeEvaluator(new_recall=0.79)

    trail = await harness.drive(evaluator=evaluator)

    assert trail[-1] == (VERIFY, VerifyOutcome.SWITCHED)
    assert evaluator.calls == [EvalTarget(kb_id, OLD_SPACE, NEW_SPACE, SEED_OWNER_ID)]
    migration = await load_migration(harness.factory, migration_id)
    assert migration.status == MigrationStatus.SWITCHED
    assert migration.eval_passed is True
    assert migration.switched_by is None  # worker 切换没有操作人
    assert migration.eval_report is not None
    assert migration.eval_report["metrics"]["new"]["recall_at_5"] == 0.79
    assert migration.retire_after is not None
    retention = timedelta(days=harness.settings.knowledge_space_retention_days)
    assert abs(migration.retire_after - datetime.now(UTC) - retention) < timedelta(minutes=1)
    state = await base_state(harness.factory, kb_id)
    assert (state.space_id, state.pending_space_id, state.previous_space_id) == (
        NEW_SPACE,
        None,
        OLD_SPACE,
    )


@pytest.mark.parametrize(
    ("evaluator", "passed"),
    [(FakeEvaluator(no_cases=True), None), (FakeEvaluator(new_recall=0.5), False)],
)
async def test_auto_switch_needs_passing_eval(
    harness: SpacesHarness, evaluator: FakeEvaluator, passed: bool | None
) -> None:
    """没有评测集（null）不算达标：auto_switch 也停在 ready，等人决定。"""
    kb_id = await seed_served_library(harness.factory, harness.hub)
    migration_id = await harness.start(kb_id, auto_switch=True)

    trail = await harness.drive(evaluator=evaluator)

    assert trail[-1] == (VERIFY, VerifyOutcome.READY)
    migration = await load_migration(harness.factory, migration_id)
    assert (migration.status, migration.eval_passed) == (MigrationStatus.READY, passed)
    assert (await base_state(harness.factory, kb_id)).space_id == OLD_SPACE


async def test_verify_finds_gap_and_returns_to_backfill(harness: SpacesHarness) -> None:
    kb_id = await seed_served_library(harness.factory, harness.hub, documents=1, chunks=2)
    migration_id = await harness.start(kb_id)
    # 一页就扫完、写过东西 → 补扫；补扫一条不缺 → 投递校验
    for _ in range(2):
        await harness.drive_one()
    assert harness.queue.names() == [VERIFY]
    # 校验之前，一篇分块已经在服务、目标空间却没有向量（模拟写集合之外的缺口）
    await write_document(
        harness.factory, harness.hub, kb_id, ["漏写的一段"], only_spaces=[OLD_SPACE]
    )

    assert await harness.drive_one() == VerifyOutcome.INCOMPLETE
    migration = await load_migration(harness.factory, migration_id)
    assert migration.status == MigrationStatus.BACKFILLING
    assert (migration.total_chunks, migration.done_chunks) == (3, 2)
    assert migration.sweep_round == 2 and migration.cursor_chunk_id is None
    [resent] = harness.queue.sent
    assert resent.name == EMBED and resent.countdown == backfill.SWEEP_COUNTDOWN_SECONDS

    await harness.drive()
    assert (await load_migration(harness.factory, migration_id)).status == MigrationStatus.READY
    assert await missing_in(harness.factory, kb_id, NEW_SPACE) == 0


# ---------------------------------------------------------------- 失败、重试


async def test_embed_failures_exhaust_retries_then_retry_resumes(harness: SpacesHarness) -> None:
    kb_id = await seed_served_library(harness.factory, harness.hub)
    harness.hub.fail_embed_spaces.add(NEW_SPACE)
    migration_id = await harness.start(kb_id)

    assert await harness.drive() == [(EMBED, BackfillOutcome.FAILED)]
    failed = await load_migration(harness.factory, migration_id)
    assert failed.status == MigrationStatus.FAILED
    assert failed.error_code == "EMBED_FAILED"
    assert failed.error_detail is not None and failed.error_detail.startswith("FAKE_EMBED")
    assert failed.lease_token is None
    assert len(new_space_calls(harness.hub)) == 1 + len(NO_RETRY_DELAYS)

    harness.hub.fail_embed_spaces.clear()
    retried = await harness.act(service.retry_migration, kb_id, migration_id)
    assert retried.status == MigrationStatus.BACKFILLING
    assert retried.error_code is None and retried.error_detail is None
    await harness.drive()
    assert (await load_migration(harness.factory, migration_id)).status == MigrationStatus.READY


@dataclass
class RejectingHub:
    """目标空间的向量化总是被上游拒收（400，不重试）。"""

    inner: FakeModelHub
    calls: list[EmbedRequest] = field(default_factory=list)

    async def get_embedding_space(self, space_id: int) -> EmbeddingSpaceOut | None:
        return await self.inner.get_embedding_space(space_id)

    async def embed(self, request: EmbedRequest) -> EmbedResponse:
        self.calls.append(request)
        raise ModelGatewayError(status_code=400, code="CONTENT_FILTERED", title="内容被拒收")


async def test_non_retryable_embed_error_fails_at_once(harness: SpacesHarness) -> None:
    kb_id = await seed_served_library(harness.factory, harness.hub)
    migration_id = await harness.start(kb_id)
    rejecting = RejectingHub(harness.hub)
    ctx = with_hub(harness.ctx, rejecting)

    outcome = await backfill.run_backfill_batch(ctx, migration_id, retry_delays=(0.0, 0.0))

    assert outcome is BackfillOutcome.FAILED
    assert len(rejecting.calls) == 1
    migration = await load_migration(harness.factory, migration_id)
    assert migration.error_detail == "CONTENT_FILTERED: 内容被拒收"


async def test_missing_target_space_fails(harness: SpacesHarness) -> None:
    kb_id = await seed_served_library(harness.factory, harness.hub)
    migration_id = await harness.start(kb_id)
    del harness.hub.spaces[NEW_SPACE]

    assert await harness.drive() == [(EMBED, BackfillOutcome.FAILED)]
    migration = await load_migration(harness.factory, migration_id)
    assert migration.error_code == "EMBEDDING_SPACE_NOT_FOUND"


def with_hub(ctx: KnowledgeWorkerContext, hub: ModelHubPort) -> KnowledgeWorkerContext:
    return KnowledgeWorkerContext(
        settings=ctx.settings,
        session_factory=ctx.session_factory,
        storage=FakeObjectStorage(),
        queue=ctx.queue,
        model_hub_factory=lambda _session: hub,
    )


# ---------------------------------------------------------------- 取消与清理


@dataclass
class CancelDuringEmbed:
    """第一次向量化目标空间时，先在另一个会话里把迁移取消，再返回向量：模拟在途的回填。"""

    inner: FakeModelHub
    harness: SpacesHarness
    kb_id: uuid.UUID
    migration_id: uuid.UUID
    canceled: bool = False

    async def get_embedding_space(self, space_id: int) -> EmbeddingSpaceOut | None:
        return await self.inner.get_embedding_space(space_id)

    async def embed(self, request: EmbedRequest) -> EmbedResponse:
        if not self.canceled:
            self.canceled = True
            await self.harness.act(service.cancel_migration, self.kb_id, self.migration_id)
        return await self.inner.embed(request)


async def test_cancel_drops_inflight_backfill_writes(harness: SpacesHarness) -> None:
    kb_id = await seed_served_library(harness.factory, harness.hub)
    migration_id = await harness.start(kb_id)
    harness.queue.take()
    hub = CancelDuringEmbed(harness.hub, harness, kb_id, migration_id)

    outcome = await backfill.run_backfill_batch(with_hub(harness.ctx, hub), migration_id)

    assert outcome is BackfillOutcome.LOST
    assert await vector_count(harness.factory, kb_id, NEW_SPACE) == 0
    migration = await load_migration(harness.factory, migration_id)
    assert migration.status == MigrationStatus.CANCELED
    assert migration.finished_at is not None
    assert (await base_state(harness.factory, kb_id)).pending_space_id is None
    assert [task.name for task in harness.queue.take()] == [PURGE]  # 只有取消投递的清理
    # 取消之后再来的回填认领不到
    assert await backfill.run_backfill_batch(harness.ctx, migration_id) is BackfillOutcome.SKIPPED


async def test_purge_deletes_in_batches_and_spares_write_set(
    harness: SpacesHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(maintenance, "PURGE_BATCH_SIZE", 2)
    monkeypatch.setattr(maintenance, "PURGE_BATCHES_PER_TASK", 2)
    kb_id, migration_id = await ready_migration(harness, documents=2, chunks=3)
    await harness.act(service.cancel_migration, kb_id, migration_id)
    [purge] = harness.queue.take()
    assert purge.args == (str(kb_id), NEW_SPACE)

    assert await maintenance.purge_space_vectors(harness.ctx, kb_id, NEW_SPACE) == 4
    assert harness.queue.names() == [PURGE]  # 没删完：重新投递自己
    assert await harness.drive() == [(PURGE, 2)]
    assert await vector_count(harness.factory, kb_id, NEW_SPACE) == 0
    # 服务空间在写集合里：清理一律拒绝
    assert await maintenance.purge_space_vectors(harness.ctx, kb_id, OLD_SPACE) == 0
    assert await vector_count(harness.factory, kb_id, OLD_SPACE) == 6


# ---------------------------------------------------------------- 回滚与退役


async def test_rollback_keeps_both_spaces_then_retire_purges_new(harness: SpacesHarness) -> None:
    kb_id, migration_id = await ready_migration(harness)
    await harness.switch(kb_id, migration_id)
    # 切换之后入库：服务空间（新）和保留期空间（旧）都写
    await write_document(harness.factory, harness.hub, kb_id, ["切换后上传的一段"])

    rolled = await harness.act(service.rollback_migration, kb_id, migration_id)

    assert rolled.status == MigrationStatus.ROLLED_BACK
    state = await base_state(harness.factory, kb_id)
    assert (state.space_id, state.previous_space_id) == (OLD_SPACE, NEW_SPACE)
    assert await missing_in(harness.factory, kb_id, OLD_SPACE) == 0

    retired = await harness.act(service.retire_migration, kb_id, migration_id)
    assert retired.status == MigrationStatus.RETIRED
    assert (await base_state(harness.factory, kb_id)).previous_space_id is None
    assert harness.queue.names() == [PURGE]
    await harness.drive()
    assert await vector_count(harness.factory, kb_id, NEW_SPACE) == 0
    assert await missing_in(harness.factory, kb_id, OLD_SPACE) == 0


async def test_rollback_refused_while_old_space_has_gap(harness: SpacesHarness) -> None:
    kb_id, migration_id = await ready_migration(harness)
    await harness.switch(kb_id, migration_id)
    await write_document(
        harness.factory, harness.hub, kb_id, ["只写了新空间"], only_spaces=[NEW_SPACE]
    )

    with pytest.raises(AppError) as caught:
        await harness.act(service.rollback_migration, kb_id, migration_id)

    assert caught.value.code == "SPACE_MIGRATION_INCOMPLETE"
    assert (await load_migration(harness.factory, migration_id)).status == MigrationStatus.SWITCHED
    assert (await base_state(harness.factory, kb_id)).space_id == NEW_SPACE


# ---------------------------------------------------------------- 巡检


async def test_reconcile_redispatches_only_stale_migrations(harness: SpacesHarness) -> None:
    long_ago = datetime.now(UTC) - timedelta(minutes=10)
    later = datetime.now(UTC) + timedelta(minutes=5)
    harness.queue.fail = True  # 发起时 broker 不通：迁移照样建好，等巡检补投
    stuck = await harness.start(await seed_served_library(harness.factory, harness.hub))
    leased = await harness.start(await seed_served_library(harness.factory, harness.hub))
    recent = await harness.start(await seed_served_library(harness.factory, harness.hub))
    verifying = await harness.start(await seed_served_library(harness.factory, harness.hub))
    waiting = await harness.start(await seed_served_library(harness.factory, harness.hub))
    harness.queue.fail = False
    assert harness.queue.sent == []
    await set_migration(harness.factory, stuck, updated_at=long_ago)
    await set_migration(harness.factory, leased, updated_at=long_ago, lease_until=later)
    await set_migration(harness.factory, verifying, status="verifying", updated_at=long_ago)
    await set_migration(harness.factory, waiting, status="ready", updated_at=long_ago)

    report = await maintenance.reconcile_space_migrations(harness.ctx)

    assert (report.redispatched, report.retired) == (2, 0)
    sent = {(task.name, task.args) for task in harness.queue.take()}
    assert sent == {(EMBED, (str(stuck),)), (VERIFY, (str(verifying),))}
    assert str(recent) not in {str(args[0]) for _, args in sent}
    # 补投刷新了 updated_at：任务还在排队时不会再补投一遍
    assert (await maintenance.reconcile_space_migrations(harness.ctx)).redispatched == 0


async def test_reconcile_retires_due_migrations(harness: SpacesHarness) -> None:
    switched_kb, switched = await ready_migration(harness)
    await harness.switch(switched_kb, switched)
    rolled_kb, rolled = await ready_migration(harness)
    await harness.switch(rolled_kb, rolled)
    await harness.act(service.rollback_migration, rolled_kb, rolled)
    not_due_kb, not_due = await ready_migration(harness)
    await harness.switch(not_due_kb, not_due)
    harness.queue.take()
    past = datetime.now(UTC) - timedelta(minutes=1)
    await set_migration(harness.factory, switched, retire_after=past)
    await set_migration(harness.factory, rolled, retire_after=past)

    report = await maintenance.reconcile_space_migrations(harness.ctx)

    assert report.retired == 2
    purges = {task.args for task in harness.queue.sent}
    assert purges == {(str(switched_kb), OLD_SPACE), (str(rolled_kb), NEW_SPACE)}
    await harness.drive()
    assert await vector_count(harness.factory, switched_kb, OLD_SPACE) == 0
    assert await vector_count(harness.factory, rolled_kb, NEW_SPACE) == 0
    for kb_id, migration_id in ((switched_kb, switched), (rolled_kb, rolled)):
        migration = await load_migration(harness.factory, migration_id)
        assert migration.status == MigrationStatus.RETIRED and migration.finished_at is not None
        assert (await base_state(harness.factory, kb_id)).previous_space_id is None
    assert (await load_migration(harness.factory, not_due)).status == MigrationStatus.SWITCHED
