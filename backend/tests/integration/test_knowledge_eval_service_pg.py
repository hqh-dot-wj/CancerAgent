"""评测（真实 PostgreSQL + pgvector）：三项指标的基线、失效用例、并发与串行，以及提交作业的服务层。

用例按段落的 content_sha 匹配：重建后段落 id 全变了，只要正文没变，用例照样有效。
提交作业：过了守卫才开始删除的库报 409；并发提交撞上部分唯一索引时按冲突返回，请求会话照常可用。
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from http import HTTPStatus

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AppError
from app.iam.permissions import ResourceType
from app.iam.principal import Principal
from app.iam.resources import ResourceRef
from app.knowledge import eval_service
from app.knowledge.enums import DocumentStatus, KnowledgeBaseStatus
from app.knowledge.eval_service import EvalContext, submit_eval_run
from app.knowledge.retrieval import EvalReport, RetrievalService, evaluate, load_eval_cases
from app.knowledge.retrieval.evaluation import EVAL_CONCURRENCY
from app.knowledge.tables import DocumentTable, EvalRunTable
from app.knowledge.text import paragraph_sha
from app.model_hub.domain import EmbedRequest, EmbedResponse, RerankRequest, RerankResponse
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.knowledge_eval_support import insert_case, insert_manual_cases, insert_run
from tests.helpers.knowledge_fakes import FakeModelHub, RecordingTaskQueue
from tests.helpers.knowledge_retrieval_corpus import (
    DIMS,
    MANUAL,
    corpus_hub,
    layout_of,
    seed_corpus,
)
from tests.helpers.knowledge_seed import SEED_OWNER_ID, seed_chunks, seed_vectors

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

GONE_SHA = "f" * 64
OVERLAP_WINDOW_S = 0.005


@dataclass
class ExclusiveHub(FakeModelHub):
    """记下同时在途的模型中心调用数的峰值。

    模型中心仓储自己串行用会话，检索服务不再加锁：评测的并发用例可以同时调模型中心。
    """

    active: int = 0
    peak: int = 0

    async def _enter(self) -> None:
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(OVERLAP_WINDOW_S)  # 让出事件循环，别的用例有机会插进来

    async def embed(self, request: EmbedRequest) -> EmbedResponse:
        await self._enter()
        try:
            return await super().embed(request)
        finally:
            self.active -= 1

    async def rerank(self, request: RerankRequest) -> RerankResponse:
        await self._enter()
        try:
            return await super().rerank(request)
        finally:
            self.active -= 1


async def run(
    factory: Factory,
    hub: FakeModelHub,
    settings: Settings,
    kb_id: uuid.UUID,
    space_id: int | None = None,
) -> EvalReport:
    async with factory() as session:
        cases = await load_eval_cases(session, kb_id)
        service = RetrievalService(session, hub, settings)
        return await evaluate(service, kb_id=kb_id, cases=cases, space_id=space_id)


async def test_evaluate_reports_baseline_and_skips_stale_cases(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = corpus_hub(1)
    doc = await seed_corpus(pg_session_factory, hub)
    manual_ids = await insert_manual_cases(pg_session_factory, doc)
    first = (doc.paragraph_ids[0], paragraph_sha(MANUAL[0]))
    # 部分失效：只按还在的那一个算；全部失效：跳过并列进报告
    partial = await insert_case(
        pg_session_factory, doc.kb_id, MANUAL[0], [first, (uuid.uuid4(), GONE_SHA)]
    )
    stale = await insert_case(pg_session_factory, doc.kb_id, "旧问题", [(uuid.uuid4(), GONE_SHA)])

    report = await run(pg_session_factory, hub, test_settings, doc.kb_id)

    runnable = [*manual_ids, partial]
    assert (report.space_id, report.case_count, report.evaluated_count) == (1, 8, len(runnable))
    assert report.stale_case_ids == (stale,)
    assert [case.case_id for case in report.per_case] == runnable
    assert report.recall_at_5 == pytest.approx(1.0)
    assert report.mrr == pytest.approx(1.0)
    assert report.vector_recall_at_5 == pytest.approx(1.0)
    # 评测固定取前 10 名、不按预算截断：6 段全部返回，而不是默认的 top_n = 5
    assert all(len(case.retrieved_paragraph_ids) == len(MANUAL) for case in report.per_case)
    assert all(case.errors == () for case in report.per_case)
    assert len(hub.embed_calls) == len(runnable)
    dumped = report.dump()
    assert dumped["stale_case_ids"] == [str(stale)]
    assert dumped["per_case"][0]["first_hit_rank"] == 1


async def test_cases_survive_a_rebuild_that_changes_paragraph_ids(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = corpus_hub(1)
    doc = await seed_corpus(pg_session_factory, hub)
    await insert_manual_cases(pg_session_factory, doc)
    # 重建出第 2 版：正文相同、段落 id 全新；旧版本的段落不再在服务
    async with pg_session_factory() as session:
        document = await session.get(DocumentTable, doc.document_id)
        assert document is not None
        rebuilt = await seed_chunks(session, document, MANUAL, doc_version=2)
        document.active_version = 2
        await session.flush()
        await seed_vectors(session, kb_id=doc.kb_id, layout=layout_of(hub, 1), hub=hub)
        await session.commit()
    new_ids = {chunk.paragraph_id for chunk in rebuilt}

    report = await run(pg_session_factory, hub, test_settings, doc.kb_id)
    assert (report.evaluated_count, report.stale_case_ids) == (len(MANUAL), ())
    assert report.recall_at_5 == pytest.approx(1.0)
    retrieved = {pid for case in report.per_case for pid in case.retrieved_paragraph_ids}
    assert retrieved <= new_ids

    # 文档删除中：期望段落都不在服务了，全部用例失效
    async with pg_session_factory() as session:
        stmt = (
            update(DocumentTable)
            .where(DocumentTable.id == doc.document_id)
            .values(status=DocumentStatus.DELETING.value)
        )
        await session.execute(stmt)
        await session.commit()
    gone = await run(pg_session_factory, hub, test_settings, doc.kb_id)
    assert (gone.evaluated_count, len(gone.stale_case_ids)) == (0, len(MANUAL))
    assert (gone.recall_at_5, gone.mrr, gone.per_case) == (0.0, 0.0, ())


async def test_evaluate_on_a_migration_target_space(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """换模型的校验：按目标空间检索，报告记的是目标空间。"""
    hub = corpus_hub(1, 2)
    doc = await seed_corpus(pg_session_factory, hub, pending_space_id=2)
    await insert_manual_cases(pg_session_factory, doc)
    report = await run(pg_session_factory, hub, test_settings, doc.kb_id, space_id=2)
    assert (report.space_id, report.evaluated_count) == (2, len(MANUAL))
    assert report.vector_recall_at_5 == pytest.approx(1.0)
    assert {call.space_id for call in hub.embed_calls} == {2}


async def test_session_bound_to_a_connection_runs_cases_one_by_one(
    pg_engine: AsyncEngine, pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = corpus_hub(1)
    doc = await seed_corpus(pg_session_factory, hub)
    await insert_manual_cases(pg_session_factory, doc)
    async with pg_engine.connect() as conn:
        session = AsyncSession(bind=conn)
        service = RetrievalService(session, hub, test_settings)
        assert not service.can_isolate
        cases = await load_eval_cases(session, doc.kb_id)
        report = await evaluate(service, kb_id=doc.kb_id, cases=cases)
        await session.close()
    assert report.evaluated_count == len(MANUAL)
    assert report.recall_at_5 == pytest.approx(1.0)


async def test_concurrent_cases_call_model_hub_concurrently(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = ExclusiveHub()
    hub.add_space(1, dims=DIMS, model_id="embed-1")
    doc = await seed_corpus(pg_session_factory, hub)
    await insert_manual_cases(pg_session_factory, doc)
    settings = test_settings.model_copy(update={"knowledge_rerank_default_route": "@rerank"})
    report = await run(pg_session_factory, hub, settings, doc.kb_id)
    assert report.evaluated_count == len(MANUAL)
    assert len(hub.embed_calls) == len(hub.rerank_calls) == len(MANUAL)
    # 6 条用例、最多 4 条并发：同时在途的调用数到得了上限，但不超过它
    assert hub.peak == EVAL_CONCURRENCY


# ---------------------------------------------------------------- 提交评测作业


def eval_context(session: AsyncSession, kb_id: uuid.UUID, audit: MemoryAuditSink) -> EvalContext:
    """不经过守卫直接调服务：模拟过了 edit 守卫之后库的状态才变。"""
    principal = Principal(
        user_id="u_editor", username="editor", display_name="编辑", permissions=frozenset()
    )
    ref = ResourceRef(ResourceType.KNOWLEDGE_BASE, str(kb_id), owner_id=SEED_OWNER_ID, name="手册")
    return EvalContext(session=session, audit=audit, principal=principal, kb=ref)


async def test_submit_on_a_kb_deleted_after_the_guard_conflicts(
    pg_session_factory: Factory,
) -> None:
    hub = corpus_hub(1)
    doc = await seed_corpus(pg_session_factory, hub, status=KnowledgeBaseStatus.DELETING.value)
    await insert_manual_cases(pg_session_factory, doc)
    audit, queue = MemoryAuditSink(), RecordingTaskQueue()

    async with pg_session_factory() as session:
        with pytest.raises(AppError) as caught:
            await submit_eval_run(eval_context(session, doc.kb_id, audit), None, queue=queue)

    assert (caught.value.status_code, caught.value.code) == (
        HTTPStatus.CONFLICT,
        "KNOWLEDGE_BASE_DELETING",
    )
    assert (audit.rows, queue.sent) == ([], [])


async def test_racing_submit_conflicts_and_keeps_the_session_usable(
    pg_session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """另一个请求在本请求查重之后、插入之前提交了作业：插入撞上部分唯一索引，按冲突返回。"""
    hub = corpus_hub(1)
    doc = await seed_corpus(pg_session_factory, hub)
    await insert_manual_cases(pg_session_factory, doc)
    winner = await insert_run(pg_session_factory, doc.kb_id)
    lookups: list[uuid.UUID] = []
    real_lookup = eval_service._active_run_id

    async def racing_lookup(session: AsyncSession, kb_id: uuid.UUID) -> uuid.UUID | None:
        lookups.append(kb_id)
        return None if len(lookups) == 1 else await real_lookup(session, kb_id)

    monkeypatch.setattr(eval_service, "_active_run_id", racing_lookup)
    audit, queue = MemoryAuditSink(), RecordingTaskQueue()

    async with pg_session_factory() as session:
        with pytest.raises(AppError) as caught:
            await submit_eval_run(eval_context(session, doc.kb_id, audit), None, queue=queue)
        # 保存点只回滚了这次插入：同一个会话还能接着查
        count = select(func.count()).select_from(EvalRunTable)
        assert (await session.execute(count)).scalar_one() == 1

    assert caught.value.code == "EVAL_RUN_ACTIVE"
    assert str(winner) in (caught.value.detail or "")
    assert len(lookups) == 2  # 插入前查重一次，撞上索引后再查一次拿到对方的 id
    assert (audit.rows, queue.sent) == ([], [])
