"""检索模块唯一入口（docs/design/knowledge-v1.md 第 8 节）。

步骤：定范围 → 各空间并发取查询向量 → 分词 → 一条 SQL 取回各路候选 → RRF 融合 → 取详情 →
重排（失败退回 RRF 顺序）→ 按段落去重、取前 top_n、按 token 预算截断。
本模块只读：SQL 自己写，不 import ingest、spaces（write_set 除外）和 *_service。
权限由调用方负责：命中测试要求 view；运行时用快照和用户可检索范围的交集。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.knowledge.errors import query_empty
from app.knowledge.ports import ModelHubPort
from app.knowledge.retrieval.assemble import build_paragraph, pick_paragraphs
from app.knowledge.retrieval.candidates import (
    CandidateQuery,
    HnswSettings,
    VectorRoute,
    fetch_candidates,
)
from app.knowledge.retrieval.details import ChunkDetail, fetch_details
from app.knowledge.retrieval.fusion import (
    Fused,
    RouteHit,
    apply_rerank,
    fuse,
    route_paragraph_shas,
)
from app.knowledge.retrieval.layouts import LAYOUTS
from app.knowledge.retrieval.models import (
    RetrievalOutcome,
    RetrievalRequest,
    RetrievalResult,
    RetrievedParagraph,
)
from app.knowledge.retrieval.neighbors import fetch_neighbors
from app.knowledge.retrieval.query_rewrite import merged_query_terms, resolve_search_queries
from app.knowledge.retrieval.rerank import call_rerank
from app.knowledge.retrieval.scope import (
    RetrievalScope,
    SpaceGroup,
    load_scope,
    resolve_rerank_target,
)
from app.knowledge.retrieval.trace import (
    KEYWORD_ROUTE,
    CandidateTrace,
    RerankTrace,
    RetrievalTrace,
    RouteTrace,
    error_label,
    vector_route,
)
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.schemas.documents import normalize_document_tags
from app.knowledge.text import TermTrie, build_tsquery, embed_text, term_trie_for
from app.knowledge.vectors import SpaceLayout, vector_literal
from app.model_hub.domain import AttributionContext, EmbedInputKind, EmbedRequest

__all__ = [
    "RetrievalOutcome",
    "RetrievalRequest",
    "RetrievalResult",
    "RetrievalService",
    "RetrievalTrace",
    "RetrievedParagraph",
]

logger = logging.getLogger(__name__)

MS_PER_SECOND = 1000.0
EMBED_FAILED = "EMBED_FAILED"
SPACE_NOT_FOUND = "EMBEDDING_SPACE_NOT_FOUND"
DIMENSION_MISMATCH = "EMBEDDING_DIMENSION_MISMATCH"


def _elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * MS_PER_SECOND


class _RouteError(Exception):
    """这一路没法检索的原因（空间不存在、维度对不上），记进执行详情。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class _Embedded:
    """一个空间取查询向量的结果；route 为空表示这一路跳过，原因在 error。"""

    group: SpaceGroup
    route: VectorRoute | None
    embed_ms: float
    error: str | None = None


@dataclass(frozen=True, slots=True)
class _Ranked:
    """重排之后的候选顺序，以及参与重排的每个分块的重排分（给执行详情用）。"""

    ordered: list[Fused]
    rerank_scores: dict[uuid.UUID, float]
    trace: RerankTrace | None


class RetrievalService:
    def __init__(self, session: AsyncSession, model_hub: ModelHubPort, settings: Settings) -> None:
        # 模型中心的门面可能和本服务共用这个会话（目录缓存未命中时读库），由模型中心的仓储
        # 自己串行用会话，模型调用可以并发。本服务自己的 SQL 不和模型中心调用同时进行：
        # 取查询向量期间不碰会话；要并发跑多次检索（评测）时用 isolated() 另开会话。
        self._session = session
        self._model_hub = model_hub
        self._settings = settings

    @property
    def session(self) -> AsyncSession:
        return self._session

    async def retrieve(
        self,
        request: RetrievalRequest,
        *,
        space_override: Mapping[uuid.UUID, int] | None = None,
    ) -> RetrievalResult:
        """space_override 只给评测用：指定某个库用哪个空间检索，不对接口开放。"""
        outcome = await self.retrieve_detailed(request, space_override=space_override)
        return outcome.result

    async def retrieve_detailed(
        self,
        request: RetrievalRequest,
        *,
        space_override: Mapping[uuid.UUID, int] | None = None,
        apply_budget: bool = True,
    ) -> RetrievalOutcome:
        """同 retrieve，另外带回各路的段落名次；评测时 apply_budget=False，不按 token 预算截断。"""
        started = time.perf_counter()
        query = request.query.strip()
        if not query:
            raise query_empty()
        scope = await load_scope(
            self._session,
            request.kb_ids,
            request.options,
            space_override,
            principal=request.principal,
        )
        params, trie = scope.params, await term_trie_for(self._session, scope.term_versions)
        queries, rewritten = await resolve_search_queries(
            self._model_hub,
            query=query,
            history=request.history,
            options=request.options,
            attribution=request.attribution,
        )
        base_terms, extra_terms = merged_query_terms(queries, trie)
        hits, routes = await self._recall_queries(scope, queries, trie, request)
        fused = fuse(
            hits,
            rrf_k=params.rrf_k,
            vector_weight=params.vector_weight,
            keyword_weight=params.keyword_weight,
        )[: params.rerank_candidates]
        details = await fetch_details(self._session, [item.chunk_id for item in fused])
        head = [item for item in fused if item.chunk_id in details]
        rerank_q = rewritten[0] if len(rewritten) == 1 else query
        ranked = await self._rerank(scope, request, query=rerank_q, head=head, details=details)
        paragraphs = await self._finalize_paragraphs(
            ranked.ordered,
            details,
            top_n=params.top_n,
            budget=params.token_budget if apply_budget else None,
            window=params.neighbor_window,
        )
        trace = _make_trace(
            (base_terms, extra_terms, rewritten),
            _options_used(scope, request.options),
            (routes, ranked, head),
            _elapsed_ms(started),
        )
        return RetrievalOutcome(
            result=RetrievalResult(paragraphs=paragraphs, trace=trace),
            route_paragraph_shas=route_paragraph_shas(hits),
        )

    async def _finalize_paragraphs(
        self,
        ordered: Sequence[Fused],
        details: Mapping[uuid.UUID, ChunkDetail],
        *,
        top_n: int,
        budget: int | None,
        window: int,
    ) -> tuple[RetrievedParagraph, ...]:
        picks = pick_paragraphs(ordered, details, top_n=top_n, budget=budget)
        neighbors = await fetch_neighbors(
            self._session, [details[pick.best.chunk_id] for pick in picks], window=window
        )
        return tuple(
            build_paragraph(pick, details, neighbors.get(pick.best.paragraph_id)) for pick in picks
        )

    @property
    def can_isolate(self) -> bool:
        """会话绑在引擎上时才能另开会话并发检索（绑在单个连接上时只能串行）。"""
        return isinstance(self._session.bind, AsyncEngine)

    @asynccontextmanager
    async def isolated(self) -> AsyncIterator[RetrievalService]:
        """同样配置、另开一个只读会话的检索服务：同一个 AsyncSession 不能并发用。"""
        bind = self._session.bind
        if not isinstance(bind, AsyncEngine):
            raise RuntimeError("会话没有绑定引擎，不能另开会话")
        async with AsyncSession(bind, expire_on_commit=False, autoflush=False) as session:
            yield RetrievalService(session, self._model_hub, self._settings)

    # ---------------------------------------------------------------- 召回

    async def _recall_queries(
        self,
        scope: RetrievalScope,
        queries: Sequence[str],
        trie: TermTrie,
        request: RetrievalRequest,
    ) -> tuple[dict[str, list[RouteHit]], tuple[RouteTrace, ...]]:
        """单查询保持原路名；多子查询时给第 2 条起的路名加 #i 后缀一并参与 RRF。"""
        if len(queries) == 1:
            q0 = queries[0]
            return await self._recall(scope, q0, build_tsquery(q0, trie), request)
        merged_hits: dict[str, list[RouteHit]] = {}
        all_traces: list[RouteTrace] = []
        for idx, sub_q in enumerate(queries):
            hits, traces = await self._recall(scope, sub_q, build_tsquery(sub_q, trie), request)
            suffix = "" if idx == 0 else f"#{idx + 1}"
            for route_name, route_hits in hits.items():
                merged_hits[f"{route_name}{suffix}"] = route_hits
            for tr in traces:
                all_traces.append(
                    tr
                    if not suffix
                    else RouteTrace(
                        route=f"{tr.route}{suffix}",
                        candidates=tr.candidates,
                        space_id=tr.space_id,
                        kb_ids=tr.kb_ids,
                        exact_scan=tr.exact_scan,
                        embed_ms=tr.embed_ms,
                        sql_ms=tr.sql_ms,
                        error=tr.error,
                    )
                )
        return merged_hits, tuple(all_traces)

    async def _recall(
        self,
        scope: RetrievalScope,
        query: str,
        tsquery: str | None,
        request: RetrievalRequest,
    ) -> tuple[dict[str, list[RouteHit]], tuple[RouteTrace, ...]]:
        """各空间的查询向量并发取（网关自带查询向量缓存）；某一路失败只跳过它自己。

        并发取向量期间不碰 self._session：模型中心可能和本服务共用这个会话。
        """
        embedded = await asyncio.gather(
            *(self._embed(group, query, request.attribution) for group in scope.groups)
        )
        opts = request.options
        tags = tuple(normalize_document_tags(opts.tags)) if opts and opts.tags else ()
        include_expired = bool(opts.include_expired) if opts is not None else False
        candidate_query = CandidateQuery(
            vector_routes=tuple(item.route for item in embedded if item.route is not None),
            keyword_kb_ids=scope.kb_ids,
            tsquery=tsquery if scope.kbs else None,
            limit=scope.params.candidates_per_route,
            max_distance=scope.params.max_vector_distance,
            tags=tags,
            include_expired=include_expired,
        )
        hnsw = HnswSettings(
            ef_search=self._settings.knowledge_hnsw_ef_search,
            max_scan_tuples=self._settings.knowledge_hnsw_max_scan_tuples,
        )
        hits, sql_ms = await fetch_candidates(self._session, candidate_query, hnsw)
        traces = [_vector_trace(item, hits, sql_ms) for item in embedded]
        if scope.kbs:
            searched = candidate_query.tsquery is not None
            traces.append(
                RouteTrace(
                    route=KEYWORD_ROUTE,
                    kb_ids=scope.kb_ids,
                    candidates=len(hits.get(KEYWORD_ROUTE, ())),
                    sql_ms=sql_ms if searched else None,
                )
            )
        return hits, tuple(traces)

    async def _embed(
        self, group: SpaceGroup, query: str, attribution: AttributionContext
    ) -> _Embedded:
        started = time.perf_counter()
        try:
            layout, vector = await self._query_vector(group.space_id, query, attribution)
            literal = vector_literal(vector)
        except Exception as exc:  # 只跳过这一路：其余空间和关键词路照常检索
            logger.warning("取查询向量失败，跳过空间 %s 的向量路", group.space_id, exc_info=True)
            code = (
                exc.code if isinstance(exc, _RouteError) else f"{EMBED_FAILED}:{error_label(exc)}"
            )
            return _Embedded(group=group, route=None, embed_ms=_elapsed_ms(started), error=code)
        embed_ms = _elapsed_ms(started)
        route = VectorRoute(
            route=vector_route(group.space_id),
            layout=layout,
            kb_ids=group.kb_ids,
            vector=literal,
            exact=group.chunk_count < self._settings.knowledge_exact_scan_threshold,
        )
        return _Embedded(group=group, route=route, embed_ms=embed_ms)

    async def _query_vector(
        self, space_id: int, query: str, attribution: AttributionContext
    ) -> tuple[SpaceLayout, Sequence[float]]:
        """维度和缓存的布局对不上时重取一次布局：空间 id 被复用时缓存会过时。"""
        layout = await LAYOUTS.layout_for(self._model_hub, space_id)
        if layout is None:
            raise _RouteError(SPACE_NOT_FOUND)
        response = await self._model_hub.embed(
            EmbedRequest(
                space_id=space_id,
                texts=(query,),
                input_kind=EmbedInputKind.QUERY,
                attribution=attribution,
            )
        )
        vector = response.vectors[0]
        if len(vector) != layout.dims:
            layout = await LAYOUTS.layout_for(self._model_hub, space_id, refresh=True)
            if layout is None or len(vector) != layout.dims:
                raise _RouteError(DIMENSION_MISMATCH)
        return layout, vector

    # ---------------------------------------------------------------- 重排

    async def _rerank(
        self,
        scope: RetrievalScope,
        request: RetrievalRequest,
        *,
        query: str,
        head: list[Fused],
        details: Mapping[uuid.UUID, ChunkDetail],
    ) -> _Ranked:
        target = resolve_rerank_target(
            request.options, scope.kbs, self._settings.knowledge_rerank_default_route
        )
        if target is None or not head:
            return _Ranked(ordered=head, rerank_scores={}, trace=None)
        documents = [
            embed_text(details[item.chunk_id].title_path, details[item.chunk_id].chunk_content)
            for item in head
        ]
        outcome = await call_rerank(
            self._model_hub,
            target=target,
            query=query,
            documents=documents,
            attribution=request.attribution,
        )
        if outcome.scores is None:
            return _Ranked(ordered=head, rerank_scores={}, trace=outcome.trace)
        ordered = apply_rerank(head, outcome.scores, scope.params.rerank_threshold)
        scores = {head[index].chunk_id: score for index, score in outcome.scores.items()}
        return _Ranked(ordered=ordered, rerank_scores=scores, trace=outcome.trace)


# ---------------------------------------------------------------- 组装


def _vector_trace(item: _Embedded, hits: Mapping[str, list[RouteHit]], sql_ms: float) -> RouteTrace:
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


def _options_used(scope: RetrievalScope, options: RetrievalOptions | None) -> dict[str, Any]:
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


def _make_trace(
    terms_pack: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]],
    options: Mapping[str, Any],
    rank_pack: tuple[tuple[RouteTrace, ...], _Ranked, Sequence[Fused]],
    total_ms: float,
) -> RetrievalTrace:
    base_terms, extra_terms, rewritten = terms_pack
    routes, ranked, head = rank_pack
    return RetrievalTrace(
        query_terms=base_terms,
        expanded_terms=extra_terms,
        rewritten_queries=rewritten,
        options=options,
        routes=routes,
        rerank=ranked.trace,
        candidates=_candidate_traces(head, ranked.rerank_scores),
        total_ms=total_ms,
    )


def _candidate_traces(
    head: Sequence[Fused], rerank_scores: Mapping[uuid.UUID, float]
) -> tuple[CandidateTrace, ...]:
    return tuple(
        CandidateTrace(
            chunk_id=item.chunk_id,
            paragraph_id=item.paragraph_id,
            ranks=dict(item.ranks),
            rrf=item.rrf,
            rerank=rerank_scores.get(item.chunk_id),
        )
        for item in head
    )
