"""混合检索（真实 PostgreSQL + pgvector）：向量路 + 关键词路 → RRF → 重排，以及各种降级与隔离。

验收（设计第 17 节）：命中测试返回带引用的段落和完整执行详情；重排失败退回 RRF 顺序；
同空间两个库互相看不到；停用文档、删除中的文档和库检索不到。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from typing import Any

import pytest
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.knowledge.enums import DocumentStatus, KnowledgeBaseStatus
from app.knowledge.retrieval import RetrievalRequest, RetrievalResult, RetrievalService
from app.knowledge.retrieval.candidates import CandidateQuery, VectorRoute, build_statement
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.knowledge.text import paragraph_sha
from app.knowledge.vectors import vector_literal
from app.model_hub.domain import ModelGatewayError
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.knowledge_retrieval_corpus import (
    MANUAL,
    SeededDoc,
    add_document,
    corpus_hub,
    layout_of,
    seed_corpus,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

RERANK_ROUTE = "@rerank"
BACKUP = MANUAL[2]
TRAVEL = ("报销需要提交发票原件", "出差住宿标准按城市分级")
HNSW_INDEX = "kb_chunk_vector_s1_hnsw"
DEFAULT_TOP_N = 5
LONG_REPEAT = 15
MAX_BUDGET = 32000


def configured(settings: Settings, **update_fields: Any) -> Settings:
    return settings.model_copy(
        update={"knowledge_rerank_default_route": RERANK_ROUTE} | update_fields
    )


async def retrieve(
    factory: Factory,
    hub: FakeModelHub,
    settings: Settings,
    kb_ids: tuple[uuid.UUID, ...],
    query: str,
    *,
    options: RetrievalOptions | None = None,
    space_override: Mapping[uuid.UUID, int] | None = None,
) -> RetrievalResult:
    async with factory() as session:
        service = RetrievalService(session, hub, settings)
        request = RetrievalRequest(kb_ids=kb_ids, query=query, options=options)
        return await service.retrieve(request, space_override=space_override)


def route_names(result: RetrievalResult) -> list[str]:
    return [route.route for route in result.trace.routes]


def paragraph_ids(result: RetrievalResult) -> list[uuid.UUID]:
    return [paragraph.paragraph_id for paragraph in result.paragraphs]


async def set_document(factory: Factory, document_id: uuid.UUID, **values: Any) -> None:
    async with factory() as session:
        stmt = update(DocumentTable).where(DocumentTable.id == document_id).values(**values)
        await session.execute(stmt)
        await session.commit()


async def set_kb(factory: Factory, kb_id: uuid.UUID, **values: Any) -> None:
    async with factory() as session:
        stmt = update(KnowledgeBaseTable).where(KnowledgeBaseTable.id == kb_id).values(**values)
        await session.execute(stmt)
        await session.commit()


async def test_hybrid_hit_returns_cited_paragraph_with_full_trace(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = corpus_hub(1)
    doc = await seed_corpus(pg_session_factory, hub)
    result = await retrieve(
        pg_session_factory, hub, configured(test_settings), (doc.kb_id,), BACKUP
    )

    top = result.paragraphs[0]
    assert top.paragraph_id == doc.paragraph_ids[2]
    assert (top.kb_id, top.document_id, top.document_name) == (
        doc.kb_id,
        doc.document_id,
        "手册.txt",
    )
    assert (top.content, top.title_path, top.chunk_ids) == (BACKUP, ("手册",), (doc.chunk_ids[2],))
    assert top.content_sha == paragraph_sha(BACKUP)
    assert top.rerank_score is not None and top.vector_distance is not None
    assert len(result.paragraphs) == DEFAULT_TOP_N  # 6 段都进了候选，按默认 top_n 取 5 段

    trace = result.trace
    assert route_names(result) == ["v:1", "kw"]
    vector, keyword = trace.routes
    assert (vector.space_id, vector.kb_ids, vector.exact_scan) == (1, (doc.kb_id,), True)
    assert vector.candidates == len(MANUAL) and vector.error is None
    assert vector.embed_ms is not None and vector.sql_ms is not None
    assert keyword.candidates >= 1 and keyword.error is None
    assert trace.query_terms
    assert trace.rerank is not None
    assert (trace.rerank.model_or_route, trace.rerank.resolved_model) == (
        RERANK_ROUTE,
        RERANK_ROUTE,
    )
    assert trace.rerank.degraded is None and trace.rerank.candidates == len(trace.candidates)
    best = next(item for item in trace.candidates if item.chunk_id == doc.chunk_ids[2])
    assert set(best.ranks) == {"v:1", "kw"} and best.rerank is not None
    dumped = json.loads(json.dumps(trace.dump()))
    assert (dumped["options"]["top_n"], dumped["options"]["rerank"]) == (DEFAULT_TOP_N, True)
    assert BACKUP not in json.dumps(dumped["candidates"])  # 执行详情不放正文
    assert hub.embed_calls[0].input_kind.value == "query"


async def test_top_n_and_token_budget_cut_the_result(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = corpus_hub(1)
    # 种子里段落的 token_count 等于字数：每段 150 字左右，200 的预算只放得下一段
    long_manual = [content * LONG_REPEAT for content in MANUAL]
    doc = await seed_corpus(pg_session_factory, hub, long_manual)
    query = long_manual[2]

    def opts(**fields: object) -> RetrievalOptions:
        return RetrievalOptions.model_validate(fields)

    two = await retrieve(
        pg_session_factory,
        hub,
        test_settings,
        (doc.kb_id,),
        query,
        options=opts(top_n=2, token_budget=MAX_BUDGET),
    )
    assert len(two.paragraphs) == len(["first", "second"])
    tight = await retrieve(
        pg_session_factory, hub, test_settings, (doc.kb_id,), query, options=opts(token_budget=200)
    )
    assert paragraph_ids(tight) == [doc.paragraph_ids[2]]


async def test_rerank_failure_falls_back_to_rrf_order(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = corpus_hub(1)
    doc = await seed_corpus(pg_session_factory, hub)
    settings = configured(test_settings)
    plain = await retrieve(
        pg_session_factory,
        hub,
        settings,
        (doc.kb_id,),
        BACKUP,
        options=RetrievalOptions.model_validate({"rerank": False}),
    )
    assert plain.trace.rerank is None

    hub.rerank_error = ModelGatewayError(status_code=503, code="UPSTREAM_DOWN")
    degraded = await retrieve(pg_session_factory, hub, settings, (doc.kb_id,), BACKUP)
    assert paragraph_ids(degraded) == paragraph_ids(plain)
    assert degraded.paragraphs[0].paragraph_id == doc.paragraph_ids[2]
    assert all(paragraph.rerank_score is None for paragraph in degraded.paragraphs)
    rerank = degraded.trace.rerank
    assert rerank is not None
    assert (rerank.degraded, rerank.error, rerank.resolved_model) == (
        "error",
        "UPSTREAM_DOWN",
        None,
    )
    assert all(item.rerank is None for item in degraded.trace.candidates)


async def test_kbs_in_the_same_space_cannot_see_each_other(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = corpus_hub(1)
    manual = await seed_corpus(pg_session_factory, hub, name="产品手册")
    travel = await seed_corpus(pg_session_factory, hub, TRAVEL, name="差旅制度")

    alone = await retrieve(pg_session_factory, hub, test_settings, (manual.kb_id,), TRAVEL[0])
    assert {paragraph.kb_id for paragraph in alone.paragraphs} <= {manual.kb_id}
    seen = {item.chunk_id for item in alone.trace.candidates}
    assert seen.isdisjoint(travel.chunk_ids)

    both = await retrieve(
        pg_session_factory, hub, test_settings, (manual.kb_id, travel.kb_id), TRAVEL[0]
    )
    assert both.paragraphs[0].paragraph_id == travel.paragraph_ids[0]
    # 同一空间的两个库合成一路向量检索
    assert route_names(both) == ["v:1", "kw"]
    assert set(both.trace.routes[0].kb_ids) == {manual.kb_id, travel.kb_id}


async def test_disabled_deleting_and_stale_content_is_not_retrievable(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = corpus_hub(1)
    doc = await seed_corpus(pg_session_factory, hub)
    disabled = await add_document(pg_session_factory, hub, doc.kb_id, ("报销需要提交发票原件",))
    deleting = await add_document(pg_session_factory, hub, doc.kb_id, ("出差住宿标准按城市分级",))
    old = await add_document(
        pg_session_factory,
        hub,
        doc.kb_id,
        ("年假按工龄计算天数",),
        chunk_fields={"doc_version": 0},  # 文档当前是第 1 版，这些是旧版本的分块
    )
    # 只改文档行、不动分块和向量上的启用标志：检索时按文档核对，标志没同步也查不到
    await set_document(pg_session_factory, disabled.document_id, enabled=False)
    await set_document(
        pg_session_factory, deleting.document_id, status=DocumentStatus.DELETING.value
    )
    hidden: list[SeededDoc] = [disabled, deleting, old]
    for seeded, query in zip(
        hidden,
        ("报销需要提交发票原件", "出差住宿标准按城市分级", "年假按工龄计算天数"),
        strict=True,
    ):
        result = await retrieve(pg_session_factory, hub, test_settings, (doc.kb_id,), query)
        assert set(paragraph_ids(result)).isdisjoint(seeded.paragraph_ids), query
        assert {item.chunk_id for item in result.trace.candidates}.isdisjoint(seeded.chunk_ids)

    await set_kb(pg_session_factory, doc.kb_id, status=KnowledgeBaseStatus.DELETING.value)
    gone = await retrieve(pg_session_factory, hub, test_settings, (doc.kb_id,), BACKUP)
    assert gone.paragraphs == () and gone.trace.routes == ()


async def test_embedding_failure_skips_only_the_vector_route(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = corpus_hub(1)
    doc = await seed_corpus(pg_session_factory, hub)
    hub.fail_embed_spaces.add(1)
    result = await retrieve(pg_session_factory, hub, test_settings, (doc.kb_id,), BACKUP)
    vector, keyword = result.trace.routes
    assert vector.error == "EMBED_FAILED:FAKE_EMBED_UNAVAILABLE"
    assert (vector.candidates, vector.sql_ms, vector.exact_scan) == (0, None, None)
    assert keyword.candidates >= 1
    assert result.paragraphs[0].paragraph_id == doc.paragraph_ids[2]
    assert result.paragraphs[0].vector_distance is None


async def test_no_hits_returns_empty_result(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = corpus_hub(1)
    doc = await seed_corpus(pg_session_factory, hub)
    options = RetrievalOptions.model_validate({"max_vector_distance": 0.0001})
    result = await retrieve(
        pg_session_factory, hub, test_settings, (doc.kb_id,), "完全无关的提问xyz", options=options
    )
    assert result.paragraphs == ()
    assert result.trace.rerank is None


async def test_large_scope_uses_hnsw_with_transaction_local_settings(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = corpus_hub(1)
    doc = await seed_corpus(pg_session_factory, hub)
    settings = test_settings.model_copy(update={"knowledge_exact_scan_threshold": 0})
    async with pg_session_factory() as session:
        service = RetrievalService(session, hub, settings)
        result = await service.retrieve(RetrievalRequest(kb_ids=(doc.kb_id,), query=BACKUP))
        current = await session.execute(
            text(
                "SELECT current_setting('hnsw.ef_search'),"
                " current_setting('hnsw.iterative_scan'),"
                " current_setting('hnsw.max_scan_tuples')"
            )
        )
        assert tuple(current.one()) == (
            str(settings.knowledge_hnsw_ef_search),
            "relaxed_order",
            str(settings.knowledge_hnsw_max_scan_tuples),
        )
    assert result.trace.routes[0].exact_scan is False
    assert result.paragraphs[0].paragraph_id == doc.paragraph_ids[2]

    plan_hnsw = await explain_candidates(pg_session_factory, hub, doc, exact=False)
    assert HNSW_INDEX in plan_hnsw, plan_hnsw
    plan_exact = await explain_candidates(pg_session_factory, hub, doc, exact=True)
    assert HNSW_INDEX not in plan_exact, plan_exact


async def explain_candidates(
    factory: Factory, hub: FakeModelHub, doc: SeededDoc, *, exact: bool
) -> str:
    """HNSW 那一路要走分区的 HNSW 索引；精确扫描那一路按「距离 + 0」排序，走不了。"""
    layout = layout_of(hub, 1)
    route = VectorRoute(
        route="v:1",
        layout=layout,
        kb_ids=(doc.kb_id,),
        vector=vector_literal(hub.vector_for(1, BACKUP)),
        exact=exact,
    )
    query = CandidateQuery(
        vector_routes=(route,), keyword_kb_ids=(), tsquery=None, limit=5, max_distance=None
    )
    built = build_statement(query)
    assert built is not None
    stmt, params = built
    async with factory() as session:
        # 表很小时规划器本来就不走 HNSW：关掉顺序扫描和排序，只看表达式能不能匹配上索引
        for setting in ("enable_seqscan", "enable_sort"):
            await session.execute(text(f"SET LOCAL {setting} = off"))
        # 参数值直接写进语句：展开的 IN 列表和 literal_execute 的空间 id 都要在编译时定下来
        compiled = stmt.params(params).compile(
            dialect=session.get_bind().dialect, compile_kwargs={"literal_binds": True}
        )
        conn = await session.connection()
        result = await conn.exec_driver_sql(f"EXPLAIN {compiled}")
        return "\n".join(str(row[0]) for row in result.all())


async def test_space_override_searches_the_given_space(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """评测和换模型用：迁移中的库按指定的目标空间检索，不看服务空间。"""
    hub = corpus_hub(1, 2)
    doc = await seed_corpus(pg_session_factory, hub, pending_space_id=2)
    result = await retrieve(
        pg_session_factory,
        hub,
        test_settings,
        (doc.kb_id,),
        BACKUP,
        space_override={doc.kb_id: 2},
    )
    assert route_names(result) == ["v:2", "kw"]
    assert result.trace.routes[0].candidates == len(MANUAL)
    assert result.paragraphs[0].paragraph_id == doc.paragraph_ids[2]
    assert [call.space_id for call in hub.embed_calls] == [2]
