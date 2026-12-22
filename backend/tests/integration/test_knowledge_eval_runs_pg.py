"""评测作业的 worker 侧（真实 PostgreSQL + pgvector）。

认领、执行、收尾、出错重试、租约、巡检、级联删除。
不经过 Celery：直接 await eval_runs 里的函数；投递的任务记在 RecordingTaskQueue 里。
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.knowledge import task_names
from app.knowledge.enums import DocumentStatus, KnowledgeBaseStatus
from app.knowledge.eval_runs import (
    MAX_EVAL_ATTEMPTS,
    RETRY_COUNTDOWN_SECONDS,
    EvalLease,
    EvalReconcileReport,
    EvalRunOutcome,
    claim_eval_run,
    evaluate_with_retrieval,
    execute_eval_run,
    reconcile_eval_runs,
)
from app.knowledge.retrieval import EvalReport
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.schemas.eval import EvalRunStatus
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.model_hub.domain import UsagePurpose
from tests.helpers.knowledge_bases_support import load_kb
from tests.helpers.knowledge_eval_support import (
    EVAL_REQUESTER,
    EvalHarness,
    db_ago,
    expire_lease,
    insert_manual_cases,
    insert_run,
    load_run,
    run_ids_of,
    set_run,
)
from tests.helpers.knowledge_fakes import SentTask
from tests.helpers.knowledge_retrieval_corpus import MANUAL, SeededDoc, corpus_hub, seed_corpus
from tests.helpers.knowledge_seed import seed_kb

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

RERANK_ROUTE = "@rerank"
QUEUED, RUNNING = EvalRunStatus.QUEUED, EvalRunStatus.RUNNING
SUCCEEDED, FAILED = EvalRunStatus.SUCCEEDED, EvalRunStatus.FAILED


@pytest.fixture
def harness(pg_session_factory: Factory, test_settings: Settings) -> EvalHarness:
    settings = test_settings.model_copy(update={"knowledge_rerank_default_route": RERANK_ROUTE})
    return EvalHarness(pg_session_factory, settings, corpus_hub(1))


async def served_library(harness: EvalHarness) -> SeededDoc:
    """一个带语料、每段一条用例的库。"""
    doc = await seed_corpus(harness.factory, harness.hub)
    await insert_manual_cases(harness.factory, doc)
    return doc


async def bare_kb(factory: Factory) -> uuid.UUID:
    async with factory() as session:
        kb = await seed_kb(session)
        await session.commit()
        return kb.id


async def broken(ctx: KnowledgeWorkerContext, lease: EvalLease) -> EvalReport:
    raise RuntimeError("检索服务出错")


def resent(run_id: uuid.UUID, countdown: float | None = None) -> SentTask:
    return SentTask(task_names.RUN_EVAL_JOB, (str(run_id),), countdown)


# ---------------------------------------------------------------- 执行与收尾


async def test_success_writes_report_and_last_eval(harness: EvalHarness) -> None:
    doc = await served_library(harness)
    before = await load_kb(harness.factory, doc.kb_id)
    assert before is not None
    run_id = await insert_run(harness.factory, doc.kb_id)

    assert await execute_eval_run(harness.ctx, run_id) is EvalRunOutcome.SUCCEEDED

    run = await load_run(harness.factory, run_id)
    assert (run.status, run.attempts, run.error_code) == (SUCCEEDED, 1, None)
    assert (run.lease_token, run.lease_until) == (None, None)
    assert run.started_at is not None and run.finished_at is not None
    assert run.started_at <= run.finished_at
    report = run.report
    assert report is not None
    assert (report["case_count"], report["evaluated_count"]) == (len(MANUAL), len(MANUAL))
    assert report["recall_at_5"] == pytest.approx(1.0)
    assert report["mrr"] == pytest.approx(1.0)
    assert len(report["per_case"]) == len(MANUAL)
    assert report["ran_by"] == EVAL_REQUESTER
    assert len(harness.hub.rerank_calls) == len(MANUAL)
    # 查询向量和重排都记在提交人名下：用途 eval_run，带库
    used = {(a.purpose, a.kb_id, a.document_id, a.user_id) for a in harness.hub.attributed()}
    assert used == {(UsagePurpose.EVAL_RUN, str(doc.kb_id), None, EVAL_REQUESTER)}

    after = await load_kb(harness.factory, doc.kb_id)
    assert after is not None
    assert after.last_eval == report
    # 评测不算改知识库设置：版本号和更新时间都不变
    assert (after.version, after.updated_at) == (before.version, before.updated_at)
    assert harness.queue.sent == []
    # 重复投递认领不到，什么都不改
    assert await execute_eval_run(harness.ctx, run_id) is EvalRunOutcome.SKIPPED
    assert (await load_run(harness.factory, run_id)).attempts == 1


async def test_options_are_restored_from_the_row(harness: EvalHarness) -> None:
    doc = await served_library(harness)
    run_id = await insert_run(harness.factory, doc.kb_id, options={"rerank": False})

    assert await execute_eval_run(harness.ctx, run_id) is EvalRunOutcome.SUCCEEDED
    assert harness.hub.rerank_calls == []


async def test_single_route_failure_is_degradation_not_error(harness: EvalHarness) -> None:
    doc = await served_library(harness)
    harness.hub.fail_embed_spaces.add(1)
    run_id = await insert_run(harness.factory, doc.kb_id)

    assert await execute_eval_run(harness.ctx, run_id) is EvalRunOutcome.SUCCEEDED
    run = await load_run(harness.factory, run_id)
    assert run.report is not None
    assert all(case["errors"] for case in run.report["per_case"])
    assert harness.queue.sent == []


async def test_all_cases_stale_fails_without_last_eval(harness: EvalHarness) -> None:
    doc = await served_library(harness)
    async with harness.factory() as session:
        stmt = (
            update(DocumentTable)
            .where(DocumentTable.id == doc.document_id)
            .values(status=DocumentStatus.DELETING.value)
        )
        await session.execute(stmt)
        await session.commit()
    run_id = await insert_run(harness.factory, doc.kb_id)

    assert await execute_eval_run(harness.ctx, run_id) is EvalRunOutcome.FAILED

    run = await load_run(harness.factory, run_id)
    assert (run.status, run.error_code, run.report) == (FAILED, "EVAL_CASES_EMPTY", None)
    assert run.finished_at is not None
    kb = await load_kb(harness.factory, doc.kb_id)
    assert kb is not None and kb.last_eval is None
    assert harness.queue.sent == []


async def test_deleting_kb_fails_without_evaluating(harness: EvalHarness) -> None:
    doc = await served_library(harness)
    run_id = await insert_run(harness.factory, doc.kb_id)
    async with harness.factory() as session:
        stmt = (
            update(KnowledgeBaseTable)
            .where(KnowledgeBaseTable.id == doc.kb_id)
            .values(status=KnowledgeBaseStatus.DELETING.value)
        )
        await session.execute(stmt)
        await session.commit()

    assert await execute_eval_run(harness.ctx, run_id) is EvalRunOutcome.FAILED

    run = await load_run(harness.factory, run_id)
    assert (run.status, run.error_code) == (FAILED, "KNOWLEDGE_BASE_DELETING")
    assert harness.hub.embed_calls == []


# ---------------------------------------------------------------- 出错与租约


async def test_errors_retry_twice_then_fail(harness: EvalHarness) -> None:
    doc = await served_library(harness)
    run_id = await insert_run(harness.factory, doc.kb_id)

    for attempt in range(1, MAX_EVAL_ATTEMPTS):
        outcome = await execute_eval_run(harness.ctx, run_id, evaluator=broken)
        assert outcome is EvalRunOutcome.RETRYING
        run = await load_run(harness.factory, run_id)
        assert (run.status, run.attempts, run.lease_token) == (QUEUED, attempt, None)
        assert harness.queue.take() == [resent(run_id, RETRY_COUNTDOWN_SECONDS)]

    assert await execute_eval_run(harness.ctx, run_id, evaluator=broken) is EvalRunOutcome.FAILED
    run = await load_run(harness.factory, run_id)
    assert (run.status, run.attempts, run.error_code) == (FAILED, MAX_EVAL_ATTEMPTS, "EVAL_FAILED")
    assert run.finished_at is not None and run.lease_token is None
    assert harness.queue.take() == []
    # 已结束的作业不再认领
    assert await execute_eval_run(harness.ctx, run_id) is EvalRunOutcome.SKIPPED
    kb = await load_kb(harness.factory, doc.kb_id)
    assert kb is not None and kb.last_eval is None


async def test_stale_lease_writes_nothing_on_success(harness: EvalHarness) -> None:
    """评测途中租约过期、被别人重新认领：原来那份结果作废，作业行和 last_eval 都不写。"""
    doc = await served_library(harness)
    run_id = await insert_run(harness.factory, doc.kb_id)
    thieves: list[EvalLease] = []

    async def stolen(ctx: KnowledgeWorkerContext, lease: EvalLease) -> EvalReport:
        await expire_lease(harness.factory, lease.run_id)
        thief = await claim_eval_run(ctx, lease.run_id)
        assert thief is not None
        thieves.append(thief)
        return await evaluate_with_retrieval(ctx, lease)

    assert await execute_eval_run(harness.ctx, run_id, evaluator=stolen) is EvalRunOutcome.LOST

    run = await load_run(harness.factory, run_id)
    [thief] = thieves
    assert (run.status, run.attempts, run.lease_token) == (RUNNING, 2, thief.token)
    assert (run.report, run.finished_at) == (None, None)
    kb = await load_kb(harness.factory, doc.kb_id)
    assert kb is not None and kb.last_eval is None


async def test_stale_lease_writes_nothing_on_error(harness: EvalHarness) -> None:
    doc = await served_library(harness)
    run_id = await insert_run(harness.factory, doc.kb_id)

    async def stolen_then_broken(ctx: KnowledgeWorkerContext, lease: EvalLease) -> EvalReport:
        await expire_lease(harness.factory, lease.run_id)
        assert await claim_eval_run(ctx, lease.run_id) is not None
        raise RuntimeError("检索服务出错")

    outcome = await execute_eval_run(harness.ctx, run_id, evaluator=stolen_then_broken)

    assert outcome is EvalRunOutcome.LOST
    run = await load_run(harness.factory, run_id)
    assert (run.status, run.attempts) == (RUNNING, 2)
    assert harness.queue.sent == []


# ---------------------------------------------------------------- 巡检


async def test_reconcile_resends_stuck_runs_and_fails_exhausted(harness: EvalHarness) -> None:
    factory = harness.factory
    long_ago = db_ago(timedelta(minutes=3))
    stuck_queued = await insert_run(factory, await bare_kb(factory))
    await set_run(factory, stuck_queued, updated_at=long_ago)
    fresh_queued = await insert_run(factory, await bare_kb(factory))
    # 执行中崩溃：租约过期、次数没用完；这个库有用例，补投之后能跑完
    crashed_doc = await served_library(harness)
    crashed = await insert_run(factory, crashed_doc.kb_id, status=RUNNING, attempts=1)
    await expire_lease(factory, crashed)
    leased = await insert_run(factory, await bare_kb(factory), status=RUNNING, attempts=1)
    await set_run(factory, leased, lease_until=db_ago(-timedelta(minutes=10)), updated_at=long_ago)
    exhausted = await insert_run(
        factory, await bare_kb(factory), status=RUNNING, attempts=MAX_EVAL_ATTEMPTS
    )
    await expire_lease(factory, exhausted)
    finished = await insert_run(factory, await bare_kb(factory), status=SUCCEEDED, attempts=1)
    await set_run(factory, finished, updated_at=long_ago)
    before = await load_run(factory, stuck_queued)

    report = await reconcile_eval_runs(harness.ctx)

    assert report == EvalReconcileReport(redispatched=2, failed=1)
    assert sorted(harness.queue.take(), key=str) == sorted(
        [resent(stuck_queued), resent(crashed)], key=str
    )
    assert (await load_run(factory, stuck_queued)).updated_at > before.updated_at
    gave_up = await load_run(factory, exhausted)
    assert (gave_up.status, gave_up.error_code) == (FAILED, "EVAL_FAILED")
    assert (gave_up.lease_token, gave_up.lease_until) == (None, None)
    assert gave_up.finished_at is not None
    for untouched, status in ((fresh_queued, QUEUED), (leased, RUNNING), (finished, SUCCEEDED)):
        assert (await load_run(factory, untouched)).status == status
    # 补投时刷新了 updated_at：紧接着再巡检一轮不会重复补投
    assert await reconcile_eval_runs(harness.ctx) == EvalReconcileReport(0, 0)
    assert harness.queue.sent == []

    # 补投的任务认领到崩溃的作业，从头再跑一次
    assert await execute_eval_run(harness.ctx, crashed) is EvalRunOutcome.SUCCEEDED
    resumed = await load_run(factory, crashed)
    assert (resumed.status, resumed.attempts) == (SUCCEEDED, 2)


async def test_runs_are_deleted_with_their_knowledge_base(harness: EvalHarness) -> None:
    factory = harness.factory
    kb_id = await bare_kb(factory)
    keep_kb = await bare_kb(factory)
    await insert_run(factory, kb_id)
    await insert_run(factory, kb_id, status=SUCCEEDED, attempts=1)
    kept = await insert_run(factory, keep_kb)

    async with factory() as session:
        await session.execute(delete(KnowledgeBaseTable).where(KnowledgeBaseTable.id == kb_id))
        await session.commit()

    assert await run_ids_of(factory, kb_id) == set()
    assert await run_ids_of(factory, keep_kb) == {kept}
