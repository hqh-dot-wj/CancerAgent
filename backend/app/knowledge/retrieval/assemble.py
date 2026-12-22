"""检索结果组装：按段落去重、取前 top_n、按 token 预算截断，拼成对外的段落结果。

从 service.py 拆出来（文件超 500 行）。只依赖融合结果和分块详情，不碰检索服务的内部状态。
挑段落时顺带记下 ordered 里每个分块的去向（knowledge-admin-v2.md 第 3.5 节），按漏斗顺序判定，
落在哪一级就记哪一级：
- merged：同一段落里有排名更靠前的分块（段落去重时并进了那个分块）；
- top_n_cut：段落去重后排在 top_n 之外；
- budget_cut：在 top_n 以内，但累加 token 数超出预算；
- returned：进入结果。
没进 ordered 的（not_reranked、below_threshold）由执行详情按重排前后的候选判定（trace_build.py）。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.knowledge.enums import CandidateOutcome, ChunkSourceType
from app.knowledge.retrieval.details import ChunkDetail
from app.knowledge.retrieval.fusion import Fused, ParagraphPick, group_paragraphs, within_budget
from app.knowledge.retrieval.models import RetrievedParagraph
from app.knowledge.retrieval.neighbors import NeighborContext

__all__ = ["Selection", "build_paragraph", "select_paragraphs"]


@dataclass(frozen=True, slots=True)
class Selection:
    """picks 是返回的段落；outcomes 是 ordered 里每个分块的去向。

    used_tokens 是 picks 的 token 数之和，即预算的已用量。
    """

    picks: list[ParagraphPick]
    outcomes: dict[uuid.UUID, CandidateOutcome]
    used_tokens: int


def _paragraph_outcome(index: int, *, kept: int, top_n: int) -> CandidateOutcome:
    if index < kept:
        return CandidateOutcome.RETURNED
    if index < top_n:
        return CandidateOutcome.BUDGET_CUT
    return CandidateOutcome.TOP_N_CUT


def select_paragraphs(
    ordered: Sequence[Fused],
    details: Mapping[uuid.UUID, ChunkDetail],
    *,
    top_n: int,
    budget: int | None,
) -> Selection:
    """budget 为空时不按预算截断（评测）。"""
    groups = group_paragraphs(ordered)
    top = groups[:top_n]
    counts = [details[pick.best.chunk_id].token_count for pick in top]
    kept = within_budget(counts, budget) if budget is not None else len(top)
    outcomes = {
        chunk_id: CandidateOutcome.MERGED for group in groups for chunk_id in group.chunk_ids[1:]
    }
    for index, group in enumerate(groups):
        outcomes[group.best.chunk_id] = _paragraph_outcome(index, kept=kept, top_n=top_n)
    return Selection(picks=top[:kept], outcomes=outcomes, used_tokens=sum(counts[:kept]))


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
