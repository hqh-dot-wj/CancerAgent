"""检索的纯函数：RRF 融合、重排排序、按段落去重、token 预算、重排目标、截断、执行详情、SQL 拼装。"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy.dialects import postgresql

from app.knowledge.enums import CandidateOutcome
from app.knowledge.retrieval.candidates import CandidateQuery, VectorRoute, build_statement
from app.knowledge.retrieval.fusion import (
    Fused,
    RouteHit,
    apply_rerank,
    fuse,
    group_paragraphs,
    route_paragraph_shas,
    within_budget,
)
from app.knowledge.retrieval.rerank import RERANK_MAX_TOKENS, call_rerank, truncate_tokens
from app.knowledge.retrieval.scope import KbScope, resolve_rerank_target
from app.knowledge.retrieval.trace import (
    CandidateTrace,
    RerankTrace,
    RetrievalTrace,
    RouteTrace,
    vector_route,
)
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.vectors import SpaceLayout
from app.model_hub.catalog.tokenizer import estimate_text_tokens
from app.model_hub.domain import AttributionContext, ModelGatewayError
from tests.helpers.knowledge_fakes import FakeModelHub

pytestmark = pytest.mark.unit

RRF_K = 60
V1 = vector_route(1)


def ids(count: int) -> list[uuid.UUID]:
    return [uuid.uuid4() for _ in range(count)]


def hit(chunk_id: uuid.UUID, score: float, paragraph_id: uuid.UUID | None = None) -> RouteHit:
    pid = paragraph_id or chunk_id
    return RouteHit(chunk_id=chunk_id, paragraph_id=pid, score=score, paragraph_sha=f"sha-{pid}")


def options(**fields: object) -> RetrievalOptions:
    return RetrievalOptions.model_validate(fields)


def kb_scope(rerank: str | None) -> KbScope:
    return KbScope(
        kb_id=uuid.uuid4(),
        space_id=1,
        term_version=0,
        chunk_count=0,
        rerank_model_or_route=rerank,
    )


# ---------------------------------------------------------------- RRF


def test_fuse_sums_weighted_reciprocal_ranks_across_routes() -> None:
    a, b, c = ids(3)
    routes = {
        V1: [hit(a, 0.1), hit(b, 0.2)],
        "kw": [hit(b, 3.0), hit(c, 1.0)],
    }
    fused = fuse(routes, rrf_k=RRF_K, vector_weight=1.0, keyword_weight=2.0)
    scores = {item.chunk_id: item.rrf for item in fused}
    assert scores[a] == pytest.approx(1 / (RRF_K + 1))
    assert scores[b] == pytest.approx(1 / (RRF_K + 2) + 2 / (RRF_K + 1))
    assert scores[c] == pytest.approx(2 / (RRF_K + 2))
    assert [item.chunk_id for item in fused] == [b, c, a]
    by_id = {item.chunk_id: item for item in fused}
    assert by_id[b].ranks == {V1: 2, "kw": 1}
    assert by_id[b].distance == pytest.approx(0.2)
    assert by_id[c].distance is None


def test_fuse_uses_smallest_distance_and_breaks_ties_deterministically() -> None:
    a, b = sorted(ids(2))
    routes = {V1: [hit(b, 0.3)], vector_route(2): [hit(a, 0.1), hit(b, 0.05)]}
    fused = fuse(routes, rrf_k=RRF_K, vector_weight=1.0, keyword_weight=1.0)
    by_id = {item.chunk_id: item for item in fused}
    assert by_id[b].distance == pytest.approx(0.05)
    # 只出现在一路、名次相同的两条同分：按最好的名次、再按 chunk_id 排
    tied = fuse(
        {V1: [hit(b, 0.1)], "kw": [hit(a, 1.0)]}, rrf_k=1, vector_weight=1, keyword_weight=1
    )
    assert [item.chunk_id for item in tied] == [a, b]


# ---------------------------------------------------------------- 重排、去重、预算


def fused_items(*paragraphs: uuid.UUID) -> list[Fused]:
    total = len(paragraphs)
    return [
        Fused(chunk_id=uuid.uuid4(), paragraph_id=pid, rrf=float(total - i), ranks={V1: i + 1})
        for i, pid in enumerate(paragraphs)
    ]


def test_apply_rerank_orders_by_score_and_keeps_unscored_last() -> None:
    head = fused_items(*ids(3))
    ordered = apply_rerank(head, {0: 0.2, 2: 0.9}, None)
    assert [item.chunk_id for item in ordered] == [
        head[2].chunk_id,
        head[0].chunk_id,
        head[1].chunk_id,
    ]
    assert ordered[0].rerank == pytest.approx(0.9)
    assert ordered[-1].rerank is None


def test_apply_rerank_threshold_drops_low_and_unscored() -> None:
    head = fused_items(*ids(3))
    ordered = apply_rerank(head, {0: 0.2, 1: 0.6}, 0.5)
    assert [item.chunk_id for item in ordered] == [head[1].chunk_id]


def test_group_paragraphs_keeps_first_chunk_as_best() -> None:
    p1, p2 = ids(2)
    ordered = fused_items(p1, p2, p1)
    picks = group_paragraphs(ordered)
    assert [pick.best.paragraph_id for pick in picks] == [p1, p2]
    assert picks[0].best is ordered[0]
    assert picks[0].chunk_ids == (ordered[0].chunk_id, ordered[2].chunk_id)


@pytest.mark.parametrize(
    ("counts", "budget", "kept"),
    [
        ([100, 100, 100], 250, 2),
        ([100, 100], 200, 2),
        ([500, 10], 200, 1),  # 第一段就超出预算也保留它
        ([], 200, 0),
    ],
)
def test_within_budget(counts: list[int], budget: int, kept: int) -> None:
    assert within_budget(counts, budget) == kept


def test_route_paragraph_shas_dedupes_paragraphs_in_rank_order() -> None:
    p1, p2 = ids(2)
    chunks = ids(3)
    routes = {V1: [hit(chunks[0], 0.1, p1), hit(chunks[1], 0.2, p1), hit(chunks[2], 0.3, p2)]}
    assert route_paragraph_shas(routes) == {V1: (f"sha-{p1}", f"sha-{p2}")}


# ---------------------------------------------------------------- 重排目标与截断


def test_rerank_target_priority() -> None:
    same = [kb_scope("@kb-rerank"), kb_scope("@kb-rerank")]
    mixed = [kb_scope("@kb-rerank"), kb_scope(None)]
    assert resolve_rerank_target(options(rerank_model_or_route="@call"), same, "@cfg") == "@call"
    assert resolve_rerank_target(None, same, "@cfg") == "@kb-rerank"
    assert resolve_rerank_target(None, mixed, "@cfg") == "@cfg"
    assert resolve_rerank_target(None, [kb_scope(None)], "") is None
    assert resolve_rerank_target(options(rerank=False), same, "@cfg") is None


def test_truncate_tokens_keeps_longest_prefix_within_limit() -> None:
    short = "安装步骤"
    assert truncate_tokens(short) == short
    long_text = "安装" * RERANK_MAX_TOKENS
    cut = truncate_tokens(long_text)
    assert estimate_text_tokens(cut) <= RERANK_MAX_TOKENS
    assert estimate_text_tokens(long_text[: len(cut) + 1]) > RERANK_MAX_TOKENS
    assert long_text.startswith(cut)


async def test_call_rerank_degrades_on_gateway_error() -> None:
    hub = FakeModelHub(rerank_error=ModelGatewayError(status_code=503, code="UPSTREAM_DOWN"))
    outcome = await call_rerank(
        hub, target="@rerank", query="安装", documents=["a", "b"], attribution=AttributionContext()
    )
    assert outcome.scores is None
    assert (outcome.trace.degraded, outcome.trace.error) == ("error", "UPSTREAM_DOWN")
    assert outcome.trace.candidates == len(["a", "b"])


async def test_call_rerank_truncates_and_maps_scores() -> None:
    hub = FakeModelHub()
    documents = ["安装依赖", "无关内容", "安装" * RERANK_MAX_TOKENS]
    outcome = await call_rerank(
        hub, target="@rerank", query="安装", documents=documents, attribution=AttributionContext()
    )
    assert outcome.scores is not None and set(outcome.scores) == {0, 1, 2}
    assert outcome.scores[0] > outcome.scores[1]
    sent = hub.rerank_calls[0].documents
    assert estimate_text_tokens(sent[2]) <= RERANK_MAX_TOKENS
    assert outcome.trace.resolved_model == "@rerank"
    assert outcome.trace.degraded is None


# ---------------------------------------------------------------- 执行详情


def test_trace_dump_is_json_and_has_no_text() -> None:
    chunk_id, paragraph_id, kb_id = ids(3)
    trace = RetrievalTrace(
        query_terms=("安装", "步骤"),
        options={"top_n": 5},
        routes=(
            RouteTrace(route=V1, space_id=1, kb_ids=(kb_id,), exact_scan=True, candidates=3),
            RouteTrace(route="kw", kb_ids=(kb_id,), candidates=1),
        ),
        rerank=RerankTrace(model_or_route="@rerank", candidates=1, ms=1.234),
        candidates=(
            CandidateTrace(
                chunk_id,
                paragraph_id,
                ranks={V1: 1},
                rrf=0.0163934426,
                rerank=0.9,
                route_scores={V1: 0.123456789},
                token_count=42,
                outcome=CandidateOutcome.RETURNED,
            ),
        ),
        total_ms=12.345,
    )
    dumped = json.loads(json.dumps(trace.dump()))
    assert dumped["routes"][0]["kb_ids"] == [str(kb_id)]
    assert dumped["candidates"][0] == {
        "chunk_id": str(chunk_id),
        "paragraph_id": str(paragraph_id),
        "ranks": {V1: 1},
        "rrf": 0.016393,
        "rerank": 0.9,
        "route_scores": {V1: 0.123457},
        "token_count": 42,
        "outcome": "returned",
    }
    assert dumped["rerank"]["ms"] == pytest.approx(1.2)
    assert dumped["total_ms"] == pytest.approx(12.3)


# ---------------------------------------------------------------- SQL 拼装


def compiled(query: CandidateQuery) -> str:
    built = build_statement(query)
    assert built is not None
    stmt, _ = built
    # psycopg 方言给字符串参数加 ::VARCHAR，去掉它只看语句结构
    return str(stmt.compile(dialect=postgresql.dialect())).replace("::VARCHAR", "")


def vector_route_of(space_id: int, *, exact: bool) -> VectorRoute:
    return VectorRoute(
        route=vector_route(space_id),
        layout=SpaceLayout(space_id=space_id, dims=8, vector_type="vector"),
        kb_ids=(uuid.uuid4(),),
        vector="[1,0,0,0,0,0,0,0]",
        exact=exact,
    )


def candidate_query(*routes: VectorRoute, tsquery: str | None = None) -> CandidateQuery:
    return CandidateQuery(
        vector_routes=routes,
        keyword_kb_ids=(uuid.uuid4(),),
        tsquery=tsquery,
        limit=50,
        max_distance=0.8,
    )


def test_statement_has_one_cte_per_route_and_exact_scan_ordering() -> None:
    sql = compiled(
        candidate_query(
            vector_route_of(1, exact=True), vector_route_of(2, exact=False), tsquery="'安装'"
        )
    )
    assert "v0 AS MATERIALIZED" in sql and "v1 AS MATERIALIZED" in sql
    assert "kw AS MATERIALIZED" in sql
    assert "UNION ALL" in sql
    assert "CAST(kb_chunk_vector.embedding AS VECTOR(8)) <=> CAST(%(q0)s AS VECTOR(8))" in sql
    # 精确扫描的那一路按 dist + 0 排序，HNSW 那一路按距离表达式本身排序
    assert sql.count("+ 0") == 1
    assert "CAST(%(tsq)s AS TSQUERY)" in sql
    # 每一路都带上段落的 content_sha，评测按它判定命中
    assert sql.count("kb_paragraph.content_sha AS paragraph_sha") == len(["v0", "v1", "kw"])
    assert (
        "kb_document.status != " in sql
        and "kb_chunk.doc_version = kb_document.active_version" in sql
    )


def test_statement_skips_keyword_route_without_terms() -> None:
    sql = compiled(candidate_query(vector_route_of(1, exact=False)))
    assert "kw" not in sql and "UNION" not in sql
    nothing = CandidateQuery(
        vector_routes=(), keyword_kb_ids=(), tsquery="'安装'", limit=50, max_distance=None
    )
    assert build_statement(nothing) is None
