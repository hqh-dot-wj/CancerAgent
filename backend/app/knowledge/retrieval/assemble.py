"""检索结果组装：按段落去重、取前 top_n、按 token 预算截断，拼成对外的段落结果。

从 service.py 拆出来（文件超 500 行）。只依赖融合结果和分块详情，不碰检索服务的内部状态。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence

from app.knowledge.enums import ChunkSourceType
from app.knowledge.retrieval.details import ChunkDetail
from app.knowledge.retrieval.fusion import Fused, ParagraphPick, group_paragraphs, within_budget
from app.knowledge.retrieval.models import RetrievedParagraph
from app.knowledge.retrieval.neighbors import NeighborContext

__all__ = ["build_paragraph", "pick_paragraphs"]


def pick_paragraphs(
    ordered: Sequence[Fused],
    details: Mapping[uuid.UUID, ChunkDetail],
    *,
    top_n: int,
    budget: int | None,
) -> list[ParagraphPick]:
    picks = group_paragraphs(ordered)[:top_n]
    if budget is not None:
        counts = [details[pick.best.chunk_id].token_count for pick in picks]
        picks = picks[: within_budget(counts, budget)]
    return picks


def build_paragraph(
    pick: ParagraphPick,
    details: Mapping[uuid.UUID, ChunkDetail],
    neighbor: NeighborContext | None,
) -> RetrievedParagraph:
    best = pick.best
    detail = details[best.chunk_id]
    matched_q = tuple(
        dict.fromkeys(
            details[cid].chunk_content
            for cid in pick.chunk_ids
            if cid in details and details[cid].source_type == ChunkSourceType.QUESTION.value
        )
    )
    return RetrievedParagraph(
        paragraph_id=detail.paragraph_id,
        kb_id=detail.kb_id,
        document_id=detail.document_id,
        document_name=detail.document_name,
        title_path=detail.title_path,
        content=detail.paragraph_content,
        page_start=detail.page_start,
        page_end=detail.page_end,
        chunk_ids=pick.chunk_ids,
        rrf_score=best.rrf,
        rerank_score=best.rerank,
        vector_distance=best.distance,
        token_count=detail.token_count,
        content_sha=detail.paragraph_sha,
        context_before=neighbor.before if neighbor is not None else (),
        context_after=neighbor.after if neighbor is not None else (),
        matched_questions=matched_q,
    )
