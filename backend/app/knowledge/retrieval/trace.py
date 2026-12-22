"""检索执行详情 RetrievalTrace（docs/design/knowledge-v1.md 第 8.3 节）。

只放 id、名次、分数和耗时，不放分块正文和查询向量；dump() 的结果可以直接序列化成 JSON。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.core.errors import AppError
from app.knowledge.enums import CandidateOutcome

__all__ = [
    "KEYWORD_ROUTE",
    "BudgetTrace",
    "CandidateTrace",
    "RerankTrace",
    "RetrievalTrace",
    "RewriteTrace",
    "RouteTrace",
    "error_label",
    "is_vector_route",
    "vector_route",
]

KEYWORD_ROUTE = "kw"
VECTOR_ROUTE_PREFIX = "v:"
# 耗时保留 1 位小数、分数保留 6 位：够排查，又不让 JSON 里满是长尾小数
MS_DIGITS = 1
SCORE_DIGITS = 6


def vector_route(space_id: int) -> str:
    """向量路的名字，如 v:1；评测按它取向量路自己的名次。"""
    return f"{VECTOR_ROUTE_PREFIX}{space_id}"


def is_vector_route(route: str) -> bool:
    return route.startswith(VECTOR_ROUTE_PREFIX)


def error_label(exc: BaseException) -> str:
    """失败原因只记错误码或异常类名：异常消息里可能带上游地址、密钥片段。"""
    return exc.code if isinstance(exc, AppError) else type(exc).__name__


def _ms(value: float | None) -> float | None:
    return None if value is None else round(value, MS_DIGITS)


def _score(value: float | None) -> float | None:
    return None if value is None else round(value, SCORE_DIGITS)


@dataclass(frozen=True, slots=True)
class RouteTrace:
    """一路召回。向量路带空间、是否精确扫描和向量化耗时；error 为空表示这一路正常执行。"""

    route: str
    candidates: int = 0
    space_id: int | None = None
    kb_ids: tuple[uuid.UUID, ...] = ()
    exact_scan: bool | None = None
    embed_ms: float | None = None
    sql_ms: float | None = None
    error: str | None = None

    def dump(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "space_id": self.space_id,
            "kb_ids": [str(kb_id) for kb_id in self.kb_ids],
            "exact_scan": self.exact_scan,
            "candidates": self.candidates,
            "embed_ms": _ms(self.embed_ms),
            "sql_ms": _ms(self.sql_ms),
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class RerankTrace:
    """重排。degraded 为 "error" 时表示调用失败、已退回 RRF 的顺序，原因在 error。"""

    model_or_route: str
    resolved_model: str | None = None
    candidates: int = 0
    ms: float | None = None
    degraded: str | None = None
    error: str | None = None

    def dump(self) -> dict[str, Any]:
        return {
            "model_or_route": self.model_or_route,
            "resolved_model": self.resolved_model,
            "candidates": self.candidates,
            "ms": _ms(self.ms),
            "degraded": self.degraded,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class RewriteTrace:
    """查询改写。degraded 取 no_model、timeout、error，降级时用原问题检索，原因在 error。"""

    model_or_route: str | None
    resolved_model: str | None = None
    ms: float | None = None
    degraded: str | None = None
    error: str | None = None

    def dump(self) -> dict[str, Any]:
        return {
            "model_or_route": self.model_or_route,
            "resolved_model": self.resolved_model,
            "ms": _ms(self.ms),
            "degraded": self.degraded,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class BudgetTrace:
    """token 预算：limit 是参数，used 是返回段落本身的 token 数之和（预算只约束这部分）。"""

    limit: int
    used: int

    def dump(self) -> dict[str, Any]:
        return {"limit": self.limit, "used": self.used}


@dataclass(frozen=True, slots=True)
class CandidateTrace:
    """一条融合候选：各路名次（从 1 开始）、各路原始分、融合分、重排分、所在段落的 token 数和去向。

    route_scores 向量路是余弦距离（越小越近），关键词路是 ts_rank_cd；outcome 见 CandidateOutcome。
    """

    chunk_id: uuid.UUID
    paragraph_id: uuid.UUID
    ranks: Mapping[str, int]
    rrf: float
    rerank: float | None = None
    route_scores: Mapping[str, float] = field(default_factory=dict)
    token_count: int = 0
    outcome: CandidateOutcome | None = None

    def dump(self) -> dict[str, Any]:
        return {
            "chunk_id": str(self.chunk_id),
            "paragraph_id": str(self.paragraph_id),
            "ranks": dict(self.ranks),
            "rrf": _score(self.rrf),
            "rerank": _score(self.rerank),
            "route_scores": {
                route: round(score, SCORE_DIGITS) for route, score in self.route_scores.items()
            },
            "token_count": self.token_count,
            "outcome": self.outcome.value if self.outcome is not None else None,
        }


@dataclass(frozen=True, slots=True)
class RetrievalTrace:
    """options 是这次实际用到的参数（合并之后的值）；rerank 为空表示这次没有重排。

    rewrite 为空表示没开改写；neighbor_ms 为空表示没补邻段；budget 为空表示没按预算截断（评测）。
    """

    query_terms: tuple[str, ...] = ()
    expanded_terms: tuple[str, ...] = ()
    rewritten_queries: tuple[str, ...] = ()
    options: Mapping[str, Any] = field(default_factory=dict)
    routes: tuple[RouteTrace, ...] = ()
    rerank: RerankTrace | None = None
    candidates: tuple[CandidateTrace, ...] = ()
    total_ms: float = 0.0
    rewrite: RewriteTrace | None = None
    neighbor_ms: float | None = None
    budget: BudgetTrace | None = None

    def dump(self) -> dict[str, Any]:
        return {
            "query_terms": list(self.query_terms),
            "expanded_terms": list(self.expanded_terms),
            "rewritten_queries": list(self.rewritten_queries),
            "options": dict(self.options),
            "routes": [route.dump() for route in self.routes],
            "rerank": self.rerank.dump() if self.rerank is not None else None,
            "candidates": [candidate.dump() for candidate in self.candidates],
            "total_ms": _ms(self.total_ms),
            "rewrite": self.rewrite.dump() if self.rewrite is not None else None,
            "neighbor_ms": _ms(self.neighbor_ms),
            "budget": self.budget.dump() if self.budget is not None else None,
        }
