"""检索第 5、7、8 步的纯函数：RRF 融合、按重排分排序、按段落去重、按 token 预算截断。

RRF 在 Python 里算，才能把各路名次记进执行详情：score(c) = Σ w_route / (rrf_k + rank_route(c))，
名次从 1 开始；所有向量路共用 vector_weight，关键词路用 keyword_weight。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from app.knowledge.retrieval.trace import is_vector_route

__all__ = [
    "Fused",
    "ParagraphPick",
    "RouteHit",
    "apply_rerank",
    "fuse",
    "group_paragraphs",
    "route_paragraph_shas",
    "within_budget",
]


@dataclass(frozen=True, slots=True)
class RouteHit:
    """某一路的一条候选。score 在向量路是余弦距离（越小越近），在关键词路是 ts_rank_cd。

    paragraph_sha 是所在段落的 content_sha：评测按它判定命中，重建后段落 id 会变，它不变。
    """

    chunk_id: uuid.UUID
    paragraph_id: uuid.UUID
    score: float
    paragraph_sha: str


@dataclass(frozen=True, slots=True)
class Fused:
    """distance 是各向量路里最小的距离，只在向量路召回过时才有。

    scores 是各路的原始分（RouteHit.score），键同 ranks，给执行详情用。
    """

    chunk_id: uuid.UUID
    paragraph_id: uuid.UUID
    rrf: float
    ranks: Mapping[str, int]
    distance: float | None = None
    rerank: float | None = None
    scores: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ParagraphPick:
    """去重后的一个段落：best 是它得分最高的分块，chunk_ids 是它命中的全部分块（按得分）。"""

    best: Fused
    chunk_ids: tuple[uuid.UUID, ...]


def fuse(
    routes: Mapping[str, Sequence[RouteHit]],
    *,
    rrf_k: int,
    vector_weight: float,
    keyword_weight: float,
) -> list[Fused]:
    """各路的 hits 已按名次排好。融合分相同的，按最好的名次、再按 chunk_id 排，结果可复现。"""
    scores: dict[uuid.UUID, float] = {}
    ranks: dict[uuid.UUID, dict[str, int]] = {}
    raw: dict[uuid.UUID, dict[str, float]] = {}
    paragraphs: dict[uuid.UUID, uuid.UUID] = {}
    distances: dict[uuid.UUID, float] = {}
    for route, hits in routes.items():
        vector = is_vector_route(route)
        weight = vector_weight if vector else keyword_weight
        for rank, hit in enumerate(hits, start=1):
            scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + weight / (rrf_k + rank)
            ranks.setdefault(hit.chunk_id, {})[route] = rank
            raw.setdefault(hit.chunk_id, {})[route] = hit.score
            paragraphs[hit.chunk_id] = hit.paragraph_id
            if vector:
                distances[hit.chunk_id] = min(distances.get(hit.chunk_id, hit.score), hit.score)
    fused = [
        Fused(
            chunk_id=chunk_id,
            paragraph_id=paragraphs[chunk_id],
            rrf=score,
            ranks=ranks[chunk_id],
            distance=distances.get(chunk_id),
            scores=raw[chunk_id],
        )
        for chunk_id, score in scores.items()
    ]
    fused.sort(key=lambda item: (-item.rrf, min(item.ranks.values()), item.chunk_id))
    return fused


def apply_rerank(
    head: Sequence[Fused], scores: Mapping[int, float], threshold: float | None
) -> list[Fused]:
    """scores 的键是 head 里的下标。按重排分从高到低；同分时 RRF 分高的在前。

    有阈值时丢掉低于阈值的候选，重排没给分的也一并丢掉；没有阈值时，没给分的按 RRF 顺序排在最后。
    """
    scored = [
        replace(item, rerank=scores[index]) for index, item in enumerate(head) if index in scores
    ]
    if threshold is not None:
        scored = [item for item in scored if (item.rerank or 0.0) >= threshold]
    scored.sort(key=lambda item: (-(item.rerank or 0.0), -item.rrf, item.chunk_id))
    if threshold is not None:
        return scored
    return scored + [item for index, item in enumerate(head) if index not in scores]


def group_paragraphs(ordered: Sequence[Fused]) -> list[ParagraphPick]:
    """按段落去重：ordered 已按最终得分排好，段落第一次出现的分块就是它得分最高的分块。"""
    groups: dict[uuid.UUID, list[Fused]] = {}
    for item in ordered:
        groups.setdefault(item.paragraph_id, []).append(item)
    return [
        ParagraphPick(best=items[0], chunk_ids=tuple(item.chunk_id for item in items))
        for items in groups.values()
    ]


def within_budget(token_counts: Sequence[int], budget: int) -> int:
    """从高分往下累加段落的 token 数，返回放得下的段落个数。

    第一段本身超出预算时也保留它：只因为一个长段落就返回空结果，对调用方没有用处。
    """
    used = 0
    for index, count in enumerate(token_counts):
        used += count
        if used > budget:
            return max(index, 1)
    return len(token_counts)


def route_paragraph_shas(
    routes: Mapping[str, Sequence[RouteHit]],
) -> dict[str, tuple[str, ...]]:
    """每一路按名次去重后的段落，取它们的 content_sha：评测看向量路自己的前 5 名。"""
    return {
        route: tuple({hit.paragraph_id: hit.paragraph_sha for hit in hits}.values())
        for route, hits in routes.items()
    }
