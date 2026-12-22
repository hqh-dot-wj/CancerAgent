"""命中测试的请求与响应（docs/design/knowledge-v1.md 第 11.4 节）。id 一律按字符串返回。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence

from pydantic import Field

from app.core.schemas import BaseSchema
from app.knowledge.enums import CandidateOutcome, ChunkSourceType
from app.knowledge.retrieval import RetrievalResult, RetrievedParagraph
from app.knowledge.retrieval.details import ChunkDetail
from app.knowledge.schemas.common import RetrievalDefaults, RetrievalOptions

__all__ = [
    "CandidatePreviewOut",
    "HitOut",
    "HitScoresOut",
    "HitTestIn",
    "HitTestOut",
    "RetrievalTraceOut",
    "TraceBudgetOut",
    "TraceCandidateOut",
    "TraceOptionsOut",
    "TraceRerankOut",
    "TraceRewriteOut",
    "TraceRouteOut",
]

QUERY_MAX_LENGTH = 500
PREVIEW_SNIPPET_CHARS = 240


class HitTestIn(BaseSchema):
    # 不设最小长度：只有空白的问题由服务层返回 400 QUERY_EMPTY，而不是笼统的 422
    query: str = Field(max_length=QUERY_MAX_LENGTH)
    options: RetrievalOptions | None = None


class HitScoresOut(BaseSchema):
    rrf: float
    rerank: float | None
    vector_distance: float | None


class HitOut(BaseSchema):
    paragraph_id: str
    document_id: str
    document_name: str
    title_path: list[str]
    content: str
    page_start: int | None
    page_end: int | None
    chunk_ids: list[str]
    scores: HitScoresOut
    context_before: list[str] = Field(default_factory=list)
    context_after: list[str] = Field(default_factory=list)
    matched_questions: list[str] = Field(default_factory=list)
    # 这一段里命中的正文分块的全文，得分高的在前：段落长时先显示命中的那一块
    matched_chunks: list[str] = Field(default_factory=list)
    token_count: int = 0

    @classmethod
    def from_paragraph(
        cls,
        paragraph: RetrievedParagraph,
        details: Mapping[uuid.UUID, ChunkDetail] | None = None,
    ) -> HitOut:
        """details 是命中测试取到的分块详情；不给时 matched_chunks 为空。"""
        return cls(
            paragraph_id=str(paragraph.paragraph_id),
            document_id=str(paragraph.document_id),
            document_name=paragraph.document_name,
            title_path=list(paragraph.title_path),
            content=paragraph.content,
            page_start=paragraph.page_start,
            page_end=paragraph.page_end,
            chunk_ids=[str(chunk_id) for chunk_id in paragraph.chunk_ids],
            scores=HitScoresOut(
                rrf=paragraph.rrf_score,
                rerank=paragraph.rerank_score,
                vector_distance=paragraph.vector_distance,
            ),
            context_before=list(paragraph.context_before),
            context_after=list(paragraph.context_after),
            matched_questions=list(paragraph.matched_questions),
            matched_chunks=_body_texts(paragraph.chunk_ids, details or {}),
            token_count=paragraph.token_count,
        )


def _body_texts(
    chunk_ids: Sequence[uuid.UUID], details: Mapping[uuid.UUID, ChunkDetail]
) -> list[str]:
    """按命中的先后取正文分块；关联问法的分块不算，它们在 matched_questions 里。"""
    found = (details.get(chunk_id) for chunk_id in chunk_ids)
    return [
        detail.chunk_content
        for detail in found
        if detail is not None and detail.source_type == ChunkSourceType.BODY
    ]


class TraceOptionsOut(RetrievalDefaults):
    """这次实际用到的检索参数（合并之后），rerank 为这次是否允许重排。"""

    rerank: bool = True
    tags: list[str] = Field(default_factory=list)
    include_expired: bool = False


class TraceRouteOut(BaseSchema):
    route: str
    space_id: int | None
    kb_ids: list[str]
    exact_scan: bool | None
    candidates: int
    embed_ms: float | None
    sql_ms: float | None
    error: str | None


class TraceRerankOut(BaseSchema):
    model_or_route: str
    resolved_model: str | None
    candidates: int
    ms: float | None
    degraded: str | None
    error: str | None


class TraceCandidateOut(BaseSchema):
    """一条融合候选（最多 100 条，按 RRF 名次）。

    route_scores 是各路原始分：向量路是余弦距离（越小越近），关键词路是 ts_rank_cd；
    token_count 是所在段落的 token 数；outcome 是这条候选的去向（knowledge-admin-v2.md 第 3.5 节）。
    """

    chunk_id: str
    paragraph_id: str
    ranks: dict[str, int]
    rrf: float
    rerank: float | None
    route_scores: dict[str, float] = Field(default_factory=dict)
    token_count: int = 0
    outcome: CandidateOutcome | None = None


class TraceRewriteOut(BaseSchema):
    """查询改写这一步；degraded 取 no_model、timeout、error，正常时为空。"""

    model_or_route: str | None
    resolved_model: str | None = None
    ms: float | None = None
    degraded: str | None = None
    error: str | None = None


class TraceBudgetOut(BaseSchema):
    """token 预算：limit 是参数，used 是结果段落本身的 token 数之和（预算不约束邻段）。"""

    limit: int
    used: int


class CandidatePreviewOut(BaseSchema):
    """命中测试里候选分块的预览：分块正文的开头。要看段落全文时按段落 id 取（决策 5）。"""

    chunk_id: str
    paragraph_id: str
    document_id: str
    document_name: str
    title_path: list[str]
    source_type: int
    snippet: str

    @classmethod
    def from_detail(cls, detail: ChunkDetail) -> CandidatePreviewOut:
        return cls(
            chunk_id=str(detail.chunk_id),
            paragraph_id=str(detail.paragraph_id),
            document_id=str(detail.document_id),
            document_name=detail.document_name,
            title_path=list(detail.title_path),
            source_type=detail.source_type,
            snippet=detail.chunk_content[:PREVIEW_SNIPPET_CHARS],
        )


class RetrievalTraceOut(BaseSchema):
    """rewrite 为空表示没开改写；neighbor_ms 为空表示没补邻段（neighbor_window 为 0）。"""

    query_terms: list[str]
    expanded_terms: list[str] = Field(default_factory=list)
    rewritten_queries: list[str] = Field(default_factory=list)
    options: TraceOptionsOut
    routes: list[TraceRouteOut]
    rerank: TraceRerankOut | None
    candidates: list[TraceCandidateOut]
    total_ms: float
    rewrite: TraceRewriteOut | None = None
    neighbor_ms: float | None = None
    budget: TraceBudgetOut | None = None


class HitTestOut(BaseSchema):
    results: list[HitOut]
    trace: RetrievalTraceOut
    candidate_previews: list[CandidatePreviewOut] = Field(default_factory=list)

    @classmethod
    def from_result(
        cls,
        result: RetrievalResult,
        *,
        previews: list[CandidatePreviewOut] | None = None,
        details: Mapping[uuid.UUID, ChunkDetail] | None = None,
    ) -> HitTestOut:
        return cls(
            results=[HitOut.from_paragraph(paragraph, details) for paragraph in result.paragraphs],
            trace=RetrievalTraceOut.model_validate(result.trace.dump()),
            candidate_previews=previews or [],
        )
