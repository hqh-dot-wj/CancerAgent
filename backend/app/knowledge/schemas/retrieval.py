"""命中测试的请求与响应（docs/design/knowledge-v1.md 第 11.4 节）。id 一律按字符串返回。"""

from __future__ import annotations

from pydantic import Field

from app.core.schemas import BaseSchema
from app.knowledge.retrieval import RetrievalResult, RetrievedParagraph
from app.knowledge.schemas.common import RetrievalDefaults, RetrievalOptions

__all__ = [
    "CandidatePreviewOut",
    "HitOut",
    "HitScoresOut",
    "HitTestIn",
    "HitTestOut",
    "RetrievalTraceOut",
    "TraceCandidateOut",
    "TraceOptionsOut",
    "TraceRerankOut",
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

    @classmethod
    def from_paragraph(cls, paragraph: RetrievedParagraph) -> HitOut:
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
        )


class TraceOptionsOut(RetrievalDefaults):
    """这次实际用到的检索参数（合并之后），rerank 为这次是否允许重排。"""

    rerank: bool = True
    tags: list[str] = Field(default_factory=list)
    include_expired: bool = False
    rewrite_query: bool = False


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
    chunk_id: str
    paragraph_id: str
    ranks: dict[str, int]
    rrf: float
    rerank: float | None


class CandidatePreviewOut(BaseSchema):
    """仅供具有 view 权限的后台命中测试「逆向诊断手术台」透视各候选分块内容与淘汰原因。"""

    chunk_id: str
    paragraph_id: str
    document_id: str
    document_name: str
    title_path: list[str]
    source_type: int
    snippet: str
    paragraph_content: str


class RetrievalTraceOut(BaseSchema):
    query_terms: list[str]
    expanded_terms: list[str] = Field(default_factory=list)
    rewritten_queries: list[str] = Field(default_factory=list)
    options: TraceOptionsOut
    routes: list[TraceRouteOut]
    rerank: TraceRerankOut | None
    candidates: list[TraceCandidateOut]
    total_ms: float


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
    ) -> HitTestOut:
        return cls(
            results=[HitOut.from_paragraph(paragraph) for paragraph in result.paragraphs],
            trace=RetrievalTraceOut.model_validate(result.trace.dump()),
            candidate_previews=previews or [],
        )
