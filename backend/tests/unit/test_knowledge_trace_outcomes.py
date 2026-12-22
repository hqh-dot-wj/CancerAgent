"""命中测试执行详情（knowledge-admin-v2.md 第 3.5 节）：六种去向、各路原始分、token 数、预算用量、
改写的降级原因，以及执行详情能原样进响应模型。都是纯函数，不连数据库。
"""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest

from app.knowledge.enums import CandidateOutcome, ChunkSourceType
from app.knowledge.retrieval.assemble import select_paragraphs
from app.knowledge.retrieval.details import ChunkDetail
from app.knowledge.retrieval.fusion import Fused, RouteHit, apply_rerank, fuse
from app.knowledge.retrieval.models import RetrievedParagraph, knowledge_attribution
from app.knowledge.retrieval.query_rewrite import (
    DEGRADED_ERROR,
    DEGRADED_NO_MODEL,
    INVALID_OUTPUT,
    RewriteOutcome,
    resolve_search_queries,
)
from app.knowledge.retrieval.scope import KbScope, resolve_rewrite_target
from app.knowledge.retrieval.trace import KEYWORD_ROUTE, RewriteTrace, RouteTrace, vector_route
from app.knowledge.retrieval.trace_build import (
    TRACE_CANDIDATES_MAX,
    Funnel,
    Ranked,
    TraceParts,
    candidate_traces,
    make_trace,
)
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.schemas.retrieval import CandidatePreviewOut, HitOut, RetrievalTraceOut
from app.model_hub.domain import ChatRequest, ChatResponse, ModelGatewayError, UsagePurpose
from tests.helpers.knowledge_fakes import FakeModelHub, chat_response

pytestmark = pytest.mark.unit

V1 = vector_route(1)
KB_ID = uuid.uuid4()
DOC_ID = uuid.uuid4()
RRF_K = 60
BUDGET = 300
TOP_N = 3
THRESHOLD = 0.5
# 七个分块：c1、c2 同一段落；c4 段落很长；c6 重排分低；c7 融合名次在重排候选数之外
TOKENS = (100, 100, 100, 1000, 50, 80, 60)
RERANK = (0.9, 0.8, 0.7, 0.6, 0.55, 0.1)
ATTRIBUTION = knowledge_attribution("usr_x", kb_id=KB_ID, purpose=UsagePurpose.HIT_TEST)


def _detail(chunk_id: uuid.UUID, paragraph_id: uuid.UUID, tokens: int) -> ChunkDetail:
    return ChunkDetail(
        chunk_id=chunk_id,
        paragraph_id=paragraph_id,
        kb_id=KB_ID,
        document_id=DOC_ID,
        document_name="手册.md",
        chunk_content="分块正文" * 100,
        title_path=("手册",),
        paragraph_content="段落全文",
        paragraph_sha=f"sha-{paragraph_id}",
        page_start=None,
        page_end=None,
        token_count=tokens,
    )


def _funnel() -> tuple[Funnel, list[uuid.UUID]]:
    chunk_ids = [uuid.uuid4() for _ in TOKENS]
    shared = uuid.uuid4()
    paragraph_ids = [shared, shared, *(uuid.uuid4() for _ in TOKENS[2:])]
    hits = {
        V1: [
            RouteHit(chunk_id=cid, paragraph_id=pid, score=0.1 * (i + 1), paragraph_sha="s")
            for i, (cid, pid) in enumerate(zip(chunk_ids, paragraph_ids, strict=True))
        ],
        KEYWORD_ROUTE: [
            RouteHit(chunk_id=chunk_ids[0], paragraph_id=shared, score=0.42, paragraph_sha="s")
        ],
    }
    fused = fuse(hits, rrf_k=RRF_K, vector_weight=1.0, keyword_weight=1.0)
    assert [item.chunk_id for item in fused] == chunk_ids
    details = {
        cid: _detail(cid, pid, tokens)
        for cid, pid, tokens in zip(chunk_ids, paragraph_ids, TOKENS, strict=True)
    }
    head = fused[: len(RERANK)]
    scores = dict(enumerate(RERANK))
    ordered = apply_rerank(head, scores, THRESHOLD)
    ranked = Ranked(
        ordered=ordered,
        rerank_scores={head[i].chunk_id: score for i, score in scores.items()},
        trace=None,
    )
    selection = select_paragraphs(ordered, details, top_n=TOP_N, budget=BUDGET)
    funnel = Funnel(window=fused, head=head, ranked=ranked, selection=selection, details=details)
    return funnel, chunk_ids


def test_every_outcome_has_its_case() -> None:
    funnel, chunk_ids = _funnel()
    outcomes = {trace.chunk_id: trace.outcome for trace in candidate_traces(funnel)}
    assert [outcomes[cid] for cid in chunk_ids] == [
        CandidateOutcome.RETURNED,
        CandidateOutcome.MERGED,  # 同一段落已有排名更靠前的 c1
        CandidateOutcome.RETURNED,
        CandidateOutcome.BUDGET_CUT,  # 在 top_n 以内，但 100 + 100 + 1000 超出 300
        CandidateOutcome.TOP_N_CUT,  # 去重后是第 4 个段落
        CandidateOutcome.BELOW_THRESHOLD,  # 重排分 0.1 低于 0.5
        CandidateOutcome.NOT_RERANKED,  # 融合名次 7，重排只取前 6
    ]
    assert [pick.best.chunk_id for pick in funnel.selection.picks] == [chunk_ids[0], chunk_ids[2]]
    assert funnel.selection.used_tokens == TOKENS[0] + TOKENS[2]


def test_candidates_carry_route_scores_tokens_and_rerank() -> None:
    funnel, chunk_ids = _funnel()
    traces = {trace.chunk_id: trace for trace in candidate_traces(funnel)}
    first = traces[chunk_ids[0]]
    assert first.route_scores == {V1: pytest.approx(0.1), KEYWORD_ROUTE: pytest.approx(0.42)}
    assert first.ranks == {V1: 1, KEYWORD_ROUTE: 1}
    assert first.token_count == TOKENS[0] and first.rerank == RERANK[0]
    assert traces[chunk_ids[-1]].rerank is None  # 没进重排
    assert traces[chunk_ids[3]].token_count == TOKENS[3]


def test_candidates_without_details_are_skipped_and_capped() -> None:
    funnel, chunk_ids = _funnel()
    details = {cid: d for cid, d in funnel.details.items() if cid != chunk_ids[-1]}
    trimmed = Funnel(
        window=funnel.window,
        head=funnel.head,
        ranked=funnel.ranked,
        selection=funnel.selection,
        details=details,
    )
    assert chunk_ids[-1] not in {trace.chunk_id for trace in candidate_traces(trimmed)}
    assert TRACE_CANDIDATES_MAX == 100


def test_no_budget_keeps_everything_within_top_n() -> None:
    funnel, chunk_ids = _funnel()
    selection = select_paragraphs(funnel.ranked.ordered, funnel.details, top_n=TOP_N, budget=None)
    assert [pick.best.chunk_id for pick in selection.picks] == [
        chunk_ids[0],
        chunk_ids[2],
        chunk_ids[3],
    ]
    assert selection.outcomes[chunk_ids[3]] is CandidateOutcome.RETURNED


def _parts(rewrite: RewriteOutcome) -> TraceParts:
    return TraceParts(
        terms=(("报销",), ("差旅",)),
        rewrite=rewrite,
        options={"top_n": TOP_N},
        routes=(RouteTrace(route=V1, space_id=1, kb_ids=(KB_ID,), candidates=7),),
    )


def test_trace_records_budget_rewrite_and_neighbors_and_fits_the_schema() -> None:
    funnel, _ = _funnel()
    rewrite = RewriteOutcome(
        queries=("差旅报销",),
        rewritten=("差旅报销",),
        trace=RewriteTrace("@chat", resolved_model="qwen", ms=12.34),
    )
    trace = make_trace(_parts(rewrite), funnel, neighbor_ms=3.21, budget=BUDGET, total_ms=50.0)
    assert trace.budget is not None
    assert (trace.budget.limit, trace.budget.used) == (BUDGET, TOKENS[0] + TOKENS[2])
    out = RetrievalTraceOut.model_validate(trace.dump())
    assert out.budget is not None and out.budget.used == TOKENS[0] + TOKENS[2]
    assert out.rewrite is not None
    assert (out.rewrite.model_or_route, out.rewrite.resolved_model) == ("@chat", "qwen")
    assert out.rewrite.ms == pytest.approx(12.3)
    assert out.neighbor_ms == pytest.approx(3.2)
    assert out.rewritten_queries == ["差旅报销"]
    assert len(out.candidates) == len(TOKENS)
    assert out.candidates[0].outcome is CandidateOutcome.RETURNED
    assert out.candidates[0].route_scores[KEYWORD_ROUTE] == pytest.approx(0.42)


def test_eval_trace_has_no_budget() -> None:
    funnel, _ = _funnel()
    trace = make_trace(
        _parts(RewriteOutcome(queries=("q",))), funnel, neighbor_ms=None, budget=None, total_ms=1.0
    )
    dumped = trace.dump()
    assert (dumped["budget"], dumped["rewrite"], dumped["neighbor_ms"]) == (None, None, None)


def test_preview_has_snippet_but_no_paragraph_content() -> None:
    funnel, chunk_ids = _funnel()
    preview = CandidatePreviewOut.from_detail(funnel.details[chunk_ids[0]])
    dumped = preview.model_dump()
    assert "paragraph_content" not in dumped
    assert len(dumped["snippet"]) < len(funnel.details[chunk_ids[0]].chunk_content)


def test_hit_carries_its_matched_body_chunks_best_first() -> None:
    """命中段落带上命中的正文分块全文（得分高的在前）；关联问法的分块、取不到详情的跳过。"""
    paragraph_id = uuid.uuid4()
    body, question, gone, second = (uuid.uuid4() for _ in range(4))
    details = {
        body: replace(_detail(body, paragraph_id, 10), chunk_content="命中的那一块"),
        question: replace(
            _detail(question, paragraph_id, 5),
            chunk_content="怎么换电池",
            source_type=ChunkSourceType.QUESTION,
        ),
        second: replace(_detail(second, paragraph_id, 10), chunk_content="另一块"),
    }
    hit = RetrievedParagraph(
        paragraph_id=paragraph_id,
        kb_id=KB_ID,
        document_id=DOC_ID,
        document_name="手册.md",
        title_path=(),
        content="段落全文",
        page_start=None,
        page_end=None,
        chunk_ids=(question, body, gone, second),
        rrf_score=0.02,
        rerank_score=None,
        vector_distance=None,
        token_count=20,
        content_sha="sha",
    )
    assert HitOut.from_paragraph(hit, details).matched_chunks == ["命中的那一块", "另一块"]
    assert HitOut.from_paragraph(hit).matched_chunks == []


# ---------------------------------------------------------------- 改写


def _kb(model: str | None) -> KbScope:
    return KbScope(
        kb_id=uuid.uuid4(),
        space_id=1,
        term_version=0,
        chunk_count=0,
        rerank_model_or_route=None,
        query_model_or_route=model,
    )


def test_rewrite_target_prefers_request_then_shared_kb_model() -> None:
    picked = RetrievalOptions(query_model_or_route="@mine")
    assert resolve_rewrite_target(picked, [_kb("@kb")]) == "@mine"
    assert resolve_rewrite_target(None, [_kb("@kb")]) == "@kb"
    assert resolve_rewrite_target(RetrievalOptions(), [_kb("@kb"), _kb("@kb")]) == "@kb"
    assert resolve_rewrite_target(None, [_kb("@a"), _kb("@b")]) is None
    assert resolve_rewrite_target(None, [_kb(None)]) is None
    assert resolve_rewrite_target(None, []) is None


async def _rewrite(hub: FakeModelHub, *, enabled: bool, target: str | None) -> RewriteOutcome:
    return await resolve_search_queries(
        hub, query="原问题", history=(), enabled=enabled, target=target, attribution=ATTRIBUTION
    )


async def test_rewrite_off_costs_nothing() -> None:
    hub = FakeModelHub()
    outcome = await _rewrite(hub, enabled=False, target="@chat")
    assert (outcome.queries, outcome.rewritten, outcome.trace) == (("原问题",), (), None)
    assert hub.chat_calls == []


async def test_rewrite_without_model_degrades_to_no_model() -> None:
    hub = FakeModelHub()
    outcome = await _rewrite(hub, enabled=True, target="  ")
    assert outcome.queries == ("原问题",) and outcome.rewritten == ()
    assert outcome.trace == RewriteTrace(None, degraded=DEGRADED_NO_MODEL)
    assert hub.chat_calls == []


async def test_rewrite_success_records_model_and_time() -> None:
    hub = FakeModelHub()
    hub.chat_handler = lambda req: chat_response('{"queries": ["甲", "乙"]}', model="qwen-turbo")
    outcome = await _rewrite(hub, enabled=True, target="@chat")
    assert outcome.queries == outcome.rewritten == ("甲", "乙")
    assert outcome.trace is not None
    assert (outcome.trace.model_or_route, outcome.trace.resolved_model) == ("@chat", "qwen-turbo")
    assert outcome.trace.degraded is None and outcome.trace.ms is not None


@pytest.mark.parametrize("reply", ["不是 JSON", '{"queries": []}', '{"other": 1}'])
async def test_invalid_rewrite_output_degrades_with_reason(reply: str) -> None:
    hub = FakeModelHub()
    hub.chat_handler = lambda req: chat_response(reply, model="qwen-turbo")
    outcome = await _rewrite(hub, enabled=True, target="@chat")
    assert outcome.queries == ("原问题",) and outcome.rewritten == ()
    assert outcome.trace is not None
    assert (outcome.trace.degraded, outcome.trace.error) == (DEGRADED_ERROR, INVALID_OUTPUT)
    assert outcome.trace.resolved_model == "qwen-turbo"


async def test_gateway_error_degrades_with_its_code() -> None:
    def _fail(_req: ChatRequest) -> ChatResponse:
        raise ModelGatewayError(status_code=503, code="CHAT_DOWN")

    hub = FakeModelHub()
    hub.chat_handler = _fail
    outcome = await _rewrite(hub, enabled=True, target="@chat")
    assert outcome.rewritten == ()
    assert outcome.trace is not None
    assert (outcome.trace.degraded, outcome.trace.error) == (DEGRADED_ERROR, "CHAT_DOWN")


def test_fused_keeps_raw_scores_per_route() -> None:
    chunk = uuid.uuid4()
    hits = {
        V1: [RouteHit(chunk_id=chunk, paragraph_id=chunk, score=0.25, paragraph_sha="s")],
        f"{V1}#2": [RouteHit(chunk_id=chunk, paragraph_id=chunk, score=0.3, paragraph_sha="s")],
    }
    [item] = fuse(hits, rrf_k=RRF_K, vector_weight=1.0, keyword_weight=1.0)
    assert isinstance(item, Fused)
    assert item.scores == {V1: 0.25, f"{V1}#2": 0.3}
    assert item.distance == 0.25
