"""执行详情的组装：从 service.py 拆出来（knowledge-admin-v2.md 第 1.1、12.2 节，service.py 超限）。

连同检索服务内部用的两个结果类 Embedded、Ranked 一起搬过来，放在 trace.py 会循环导入。
候选扩到全部融合候选（最多 TRACE_CANDIDATES_MAX 条，按 RRF 名次），每条带去向 outcome：
- not_reranked：融合名次在 rerank_candidates 之外，没进重排（关掉重排时这一刀同样存在）；
- below_threshold：进了重排，但重排分低于阈值（含重排没给分、又设了阈值的）；
- merged、top_n_cut、budget_cut、returned：见 assemble.py。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.knowledge.enums import CandidateOutcome
from app.knowledge.retrieval.assemble import Selection
from app.knowledge.retrieval.candidates import VectorRoute
from app.knowledge.retrieval.details import ChunkDetail
from app.knowledge.retrieval.fusion import Fused, RouteHit
from app.knowledge.retrieval.query_rewrite import RewriteOutcome
from app.knowledge.retrieval.scope import RetrievalScope, SpaceGroup
from app.knowledge.retrieval.trace import (
    BudgetTrace,
    CandidateTrace,
    RerankTrace,
    RetrievalTrace,
    RouteTrace,
    vector_route,
)
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.schemas.documents import normalize_document_tags

__all__ = [
    "TRACE_CANDIDATES_MAX",
    "Embedded",
    "Funnel",
    "Ranked",
    "TraceParts",
    "candidate_traces",
    "make_trace",
    "options_used",
    "vector_trace",
]

# 执行详情最多列这么多条融合候选（决策 5）；rerank_candidates 的上限也是 100，进了重排的都在里面
TRACE_CANDIDATES_MAX = 100


@dataclass(frozen=True, slots=True)
class Embedded:
    """一个空间取查询向量的结果；route 为空表示这一路跳过，原因在 error。"""

    group: SpaceGroup
    route: VectorRoute | None
    embed_ms: float
    error: str | None = None


@dataclass(frozen=True, slots=True)
class Ranked:
    """重排之后的候选顺序，以及参与重排的每个分块的重排分（给执行详情用）。"""

    ordered: list[Fused]
    rerank_scores: dict[uuid.UUID, float]
    trace: RerankTrace | None


@dataclass(frozen=True, slots=True)
class Funnel:
    """融合之后的各级。

    window 是融合候选的前 TRACE_CANDIDATES_MAX 条（RRF 顺序），head 是进了重排的，ranked 是重排
    （和阈值）之后的顺序，selection 是段落去重、top_n、预算之后的结果。

    details 覆盖 window 里能取到详情的分块（两条语句之间被并发删掉的不在里面）。
    """

    window: Sequence[Fused]
    head: Sequence[Fused]
    ranked: Ranked
    selection: Selection
    details: Mapping[uuid.UUID, ChunkDetail]


@dataclass(frozen=True, slots=True)
class TraceParts:
    """召回之前的部分：分词（基础词、同义词展开）、改写、实际参数、各路召回。"""

    terms: tuple[tuple[str, ...], tuple[str, ...]]
    rewrite: RewriteOutcome
    options: Mapping[str, Any]
    routes: tuple[RouteTrace, ...]


def vector_trace(item: Embedded, hits: Mapping[str, list[RouteHit]], sql_ms: float) -> RouteTrace:
    name = vector_route(item.group.space_id)
    executed = item.route is not None
    return RouteTrace(
        route=name,
        space_id=item.group.space_id,
        kb_ids=item.group.kb_ids,
        exact_scan=item.route.exact if item.route is not None else None,
        candidates=len(hits.get(name, ())),
        embed_ms=item.embed_ms,
        sql_ms=sql_ms if executed else None,
        error=item.error,
    )


def options_used(scope: RetrievalScope, options: RetrievalOptions | None) -> dict[str, Any]:
    """实际用到的参数：合并后的检索参数，加上这次是否允许重排及过滤项。"""
    used = scope.params.model_dump(mode="json")
    used["rerank"] = options.rerank if options is not None else True
    if options is not None and options.tags:
        used["tags"] = normalize_document_tags(options.tags)
    if options is not None and options.include_expired:
        used["include_expired"] = True
    if options is not None and options.rewrite_query:
        used["rewrite_query"] = True
    return used


def make_trace(
    parts: TraceParts,
    funnel: Funnel,
    *,
    neighbor_ms: float | None,
    budget: int | None,
    total_ms: float,
) -> RetrievalTrace:
    """budget 是这次用的 token 预算，为空表示没按预算截断（评测），执行详情里不记预算。"""
    base_terms, extra_terms = parts.terms
    used = None
    if budget is not None:
        used = BudgetTrace(limit=budget, used=funnel.selection.used_tokens)
    return RetrievalTrace(
        query_terms=base_terms,
        expanded_terms=extra_terms,
        rewritten_queries=parts.rewrite.rewritten,
        options=parts.options,
        routes=parts.routes,
        rerank=funnel.ranked.trace,
        candidates=candidate_traces(funnel),
        total_ms=total_ms,
        rewrite=parts.rewrite.trace,
        neighbor_ms=neighbor_ms,
        budget=used,
    )


def _outcome(item: Fused, funnel: Funnel, head_ids: frozenset[uuid.UUID]) -> CandidateOutcome:
    picked = funnel.selection.outcomes.get(item.chunk_id)
    if picked is not None:
        return picked
    if item.chunk_id in head_ids:
        return CandidateOutcome.BELOW_THRESHOLD
    return CandidateOutcome.NOT_RERANKED


def candidate_traces(funnel: Funnel) -> tuple[CandidateTrace, ...]:
    head_ids = frozenset(item.chunk_id for item in funnel.head)
    rerank_scores = funnel.ranked.rerank_scores
    return tuple(
        CandidateTrace(
            chunk_id=item.chunk_id,
            paragraph_id=item.paragraph_id,
            ranks=dict(item.ranks),
            rrf=item.rrf,
            rerank=rerank_scores.get(item.chunk_id),
            route_scores=dict(item.scores),
            token_count=funnel.details[item.chunk_id].token_count,
            outcome=_outcome(item, funnel, head_ids),
        )
        for item in funnel.window
        if item.chunk_id in funnel.details
    )
