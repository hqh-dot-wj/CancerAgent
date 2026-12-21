"""检索第 4 步：一条 SQL 取回各路候选（docs/design/knowledge-v1.md 第 8.2 节）。

每个空间一个向量 CTE，再加一个关键词 CTE，UNION ALL 后按路分组，组内按分数排出名次。
- 向量表达式由 vectors.cosine_distance 生成，和分区的 HNSW 索引表达式逐字一致；
- 精确扫描时 CTE 按 dist + 0 排序，走不了 HNSW：小库在大分区里经 HNSW 过滤可能凑不够候选；
- 距离阈值写在 CTE 外面；可检索性（分块启用、文档当前版本、文档启用且不在删除、库 active）
  也在 CTE 外面按候选回表核对，CTE 本身只留能走索引的条件。
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    BindParameter,
    ColumnElement,
    CompoundSelect,
    Float,
    Integer,
    Select,
    SQLColumnExpression,
    String,
    Text,
    bindparam,
    func,
    literal,
    literal_column,
    or_,
    select,
    text,
    union_all,
)
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge.enums import DocumentStatus, KnowledgeBaseStatus
from app.knowledge.retrieval.fusion import RouteHit
from app.knowledge.retrieval.trace import KEYWORD_ROUTE, is_vector_route
from app.knowledge.tables import (
    ChunkTable,
    ChunkVectorTable,
    DocumentTable,
    KnowledgeBaseTable,
    ParagraphTable,
)
from app.knowledge.vectors import SpaceLayout, cosine_distance

__all__ = ["CandidateQuery", "HnswSettings", "VectorRoute", "build_statement", "fetch_candidates"]

MS_PER_SECOND = 1000.0
TSQUERY_PARAM = "tsq"

# 每一路的输出列都是 (route, chunk_id, paragraph_id, paragraph_sha, score)，才能 UNION ALL 在一起
type _Branch = Select[str, Any, uuid.UUID, str, Any]
type _Statement = _Branch | CompoundSelect[str, Any, uuid.UUID, str, Any]

# 只在本事务内生效（第三个参数 true）；relaxed_order 让带过滤条件的 HNSW 扫描能继续往下找
_HNSW_SETTINGS = text(
    "SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true),"
    " set_config('hnsw.ef_search', :ef_search, true),"
    " set_config('hnsw.max_scan_tuples', :max_scan_tuples, true)"
)


@dataclass(frozen=True, slots=True)
class VectorRoute:
    """vector 是查询向量的 pgvector 文本字面量（vectors.vector_literal 的结果）。"""

    route: str
    layout: SpaceLayout
    kb_ids: tuple[uuid.UUID, ...]
    vector: str
    exact: bool


@dataclass(frozen=True, slots=True)
class CandidateQuery:
    vector_routes: tuple[VectorRoute, ...]
    keyword_kb_ids: tuple[uuid.UUID, ...]
    tsquery: str | None  # 没有检索词时为空，跳过关键词路
    limit: int
    max_distance: float | None
    tags: tuple[str, ...] = ()
    include_expired: bool = False


@dataclass(frozen=True, slots=True)
class HnswSettings:
    ef_search: int
    max_scan_tuples: int


def _vector_param(index: int) -> str:
    return f"q{index}"


def _visible(stmt: _Branch, chunk_id: ColumnElement[Any], query: CandidateQuery) -> _Branch:
    """候选回表核对可检索性：别的库、停用段落/文档、删除中、旧版本、已过期或标签不匹配的排除在外。

    顺带取段落的 content_sha，评测按它判定命中。
    """
    chunk, document, kb = ChunkTable, DocumentTable, KnowledgeBaseTable
    conditions: list[SQLColumnExpression[bool]] = [
        chunk.enabled,
        ParagraphTable.enabled,
        chunk.doc_version == document.active_version,
        document.enabled,
        document.status != DocumentStatus.DELETING.value,
        kb.status == KnowledgeBaseStatus.ACTIVE.value,
    ]
    if not query.include_expired:
        conditions.append(or_(document.expires_at.is_(None), document.expires_at > func.now()))
    if query.tags:
        conditions.append(document.tags.overlap(list(query.tags)))
    return (
        stmt.join(chunk, chunk.id == chunk_id)
        .join(ParagraphTable, ParagraphTable.id == chunk.paragraph_id)
        .join(document, document.id == chunk.document_id)
        .join(kb, kb.id == chunk.kb_id)
        .where(*conditions)
    )


def _vector_branch(index: int, route: VectorRoute, query: CandidateQuery) -> _Branch:
    vec = ChunkVectorTable
    dist = cosine_distance(route.layout, vec.embedding.expression, _vector_param(index))
    # 空间 id 直接写进 SQL：分区在规划时就裁剪掉，不依赖预编译后的运行时裁剪
    space: BindParameter[int] = bindparam(
        f"space_{index}", route.layout.space_id, type_=Integer, literal_execute=True
    )
    ordering = dist + literal_column("0") if route.exact else dist
    nearest = (
        select(vec.chunk_id.label("chunk_id"), dist.label("dist"))
        .where(vec.space_id == space, vec.kb_id.in_(route.kb_ids), vec.enabled)
        .order_by(ordering)
        .limit(query.limit)
        .cte(f"v{index}")
        .prefix_with("MATERIALIZED")
    )
    branch = select(
        literal(route.route, String).label("route"),
        nearest.c.chunk_id,
        ChunkTable.paragraph_id,
        ParagraphTable.content_sha.label("paragraph_sha"),
        nearest.c.dist.label("score"),
    ).select_from(nearest)
    branch = _visible(branch, nearest.c.chunk_id, query)
    if query.max_distance is not None:
        branch = branch.where(nearest.c.dist <= query.max_distance)
    return branch


def _keyword_branch(query: CandidateQuery) -> _Branch:
    chunk = ChunkTable
    tsquery = sql_cast(bindparam(TSQUERY_PARAM, type_=Text), TSQUERY)
    rank = func.ts_rank_cd(chunk.tsv, tsquery, type_=Float)
    matched = (
        select(chunk.id.label("chunk_id"), rank.label("score"))
        .where(
            chunk.kb_id.in_(query.keyword_kb_ids),
            chunk.enabled,
            chunk.tsv.bool_op("@@")(tsquery),
        )
        .order_by(rank.desc(), chunk.id)
        .limit(query.limit)
        .cte("kw")
        .prefix_with("MATERIALIZED")
    )
    branch = select(
        literal(KEYWORD_ROUTE, String).label("route"),
        matched.c.chunk_id,
        ChunkTable.paragraph_id,
        ParagraphTable.content_sha.label("paragraph_sha"),
        matched.c.score,
    ).select_from(matched)
    return _visible(branch, matched.c.chunk_id, query)


def build_statement(query: CandidateQuery) -> tuple[_Statement, dict[str, Any]] | None:
    """各路拼成一条语句，返回语句和参数；一路都没有时返回 None。"""
    branches = [_vector_branch(i, route, query) for i, route in enumerate(query.vector_routes)]
    params: dict[str, Any] = {
        _vector_param(i): route.vector for i, route in enumerate(query.vector_routes)
    }
    if query.tsquery is not None and query.keyword_kb_ids:
        branches.append(_keyword_branch(query))
        params[TSQUERY_PARAM] = query.tsquery
    if not branches:
        return None
    if len(branches) == 1:
        return branches[0], params
    return union_all(*branches), params


def _nearest_first(hit: RouteHit) -> tuple[float, uuid.UUID]:
    return hit.score, hit.chunk_id


def _best_first(hit: RouteHit) -> tuple[float, uuid.UUID]:
    return -hit.score, hit.chunk_id


def _group(rows: Sequence[Any]) -> dict[str, list[RouteHit]]:
    """组内按分数排名次，不依赖 UNION ALL 的输出顺序：向量路距离升序，关键词路分数降序。

    同分时按 chunk_id 排，名次可复现。
    """
    grouped: dict[str, list[RouteHit]] = {}
    for row in rows:
        hit = RouteHit(
            chunk_id=row.chunk_id,
            paragraph_id=row.paragraph_id,
            score=float(row.score),
            paragraph_sha=row.paragraph_sha,
        )
        grouped.setdefault(row.route, []).append(hit)
    for route, hits in grouped.items():
        hits.sort(key=_nearest_first if is_vector_route(route) else _best_first)
    return grouped


async def fetch_candidates(
    session: AsyncSession, query: CandidateQuery, hnsw: HnswSettings
) -> tuple[dict[str, list[RouteHit]], float]:
    """返回各路的候选（已按名次排好）和这条 SQL 的耗时（毫秒）。"""
    built = build_statement(query)
    if built is None:
        return {}, 0.0
    stmt, params = built
    started = time.perf_counter()
    if any(not route.exact for route in query.vector_routes):
        await session.execute(
            _HNSW_SETTINGS,
            {"ef_search": str(hnsw.ef_search), "max_scan_tuples": str(hnsw.max_scan_tuples)},
        )
    result = await session.execute(stmt, params)
    rows = result.all()
    return _group(rows), (time.perf_counter() - started) * MS_PER_SECOND
