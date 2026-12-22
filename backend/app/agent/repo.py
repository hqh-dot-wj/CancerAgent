"""agent 模块 - 数据访问层（仅限本模块内部调用）。

- 只返回 active 的智能体：软删除的行对所有接口都当作不存在（第 12.6 节）；
- 写智能体行之前用 FOR NO KEY UPDATE 锁住：新建运行时外键检查会给智能体行加 KEY SHARE 锁，
  FOR UPDATE 和它互相等，NO KEY UPDATE 不会；
- agent_version 不可变：这里没有更新版本的函数（第 11.2 节）。
"""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import ColumnElement, String, cast, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.enums import AgentKind, AgentStatus
from app.agent.errors import invalid_cursor
from app.agent.tables import AgentTable, AgentVersionTable
from app.core.pagination import (
    CursorPage,
    CursorPayload,
    capped_count,
    decode_cursor,
    encode_cursor,
    keyset_after,
)
from app.iam.permissions import ResourceType
from app.iam.visibility import VisibleScope

__all__ = [
    "AgentFilters",
    "AgentHead",
    "RowPage",
    "add_agent",
    "add_version",
    "count_owned_agents",
    "find_current_versions_referencing",
    "find_drafts_referencing",
    "get_agent",
    "get_agent_heads",
    "get_agent_names",
    "get_agents_with_current",
    "get_max_version",
    "get_owner_and_name",
    "get_version",
    "get_version_agent_ids",
    "get_versions",
    "get_versions_of_active_agents",
    "list_agents",
    "list_versions",
    "lock_agent",
    "parse_uuid",
    "set_owner",
    "set_owner_for_all",
]

_ACTIVE = AgentStatus.ACTIVE.value
LIKE_ESCAPE = "\\"


def parse_uuid(raw: str) -> uuid.UUID | None:
    """路径、请求体里的 id 不是合法 UUID 时按不存在处理（调用方返回 404）。"""
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        return None


# ---------------------------------------------------------------- 智能体


async def get_agent(session: AsyncSession, agent_id: uuid.UUID) -> AgentTable | None:
    stmt = select(AgentTable).where(AgentTable.id == agent_id, AgentTable.status == _ACTIVE)
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_agent(session: AsyncSession, agent_id: uuid.UUID) -> AgentTable | None:
    """锁住智能体这一行，读到的是最新值；守卫之后才被删除的（并发）返回 None。

    key_share=True 在 PostgreSQL 上是 FOR NO KEY UPDATE：不挡住只引用这一行的外键写入
    （如运行记录插入），只挡住同时改这一行的写操作。
    """
    stmt = (
        select(AgentTable)
        .where(AgentTable.id == agent_id, AgentTable.status == _ACTIVE)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def add_agent(session: AsyncSession, row: AgentTable) -> None:
    session.add(row)
    await session.flush()


@dataclass(frozen=True, slots=True)
class AgentFilters:
    """列表的筛选：q 按名称包含匹配；published 为真只列有当前版本的，为假只列没发布过的。"""

    q: str | None = None
    kind: AgentKind | None = None
    published: bool | None = None


@dataclass(frozen=True, slots=True)
class RowPage[T]:
    rows: list[T]
    has_more: bool
    total: int
    total_capped: bool

    def to_page[O](self, items: list[O], cursor_of: Callable[[T], str]) -> CursorPage[O]:
        last = self.rows[-1] if self.rows and self.has_more else None
        return CursorPage(
            items=items,
            next_cursor=cursor_of(last) if last is not None else None,
            has_more=self.has_more,
            total=self.total,
            total_capped=self.total_capped,
        )


def agent_cursor(row: AgentTable) -> str:
    return encode_cursor(CursorPayload(sort_value=row.updated_at.isoformat(), id=str(row.id)))


def _parse_agent_cursor(cursor: str) -> tuple[datetime, str]:
    payload = decode_cursor(cursor)
    try:
        at = datetime.fromisoformat(payload.sort_value)
        row_id = uuid.UUID(payload.id)
    except ValueError as exc:
        raise invalid_cursor() from exc
    return (at if at.tzinfo is not None else at.replace(tzinfo=UTC)), str(row_id)


def _contains_pattern(query: str) -> str:
    """LIKE 的包含匹配，转义 \\ % _：用户输入只按字面匹配。"""
    escaped = query.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
    escaped = escaped.replace("%", f"{LIKE_ESCAPE}%").replace("_", f"{LIKE_ESCAPE}_")
    return f"%{escaped}%"


def _filter_conditions(scope: VisibleScope, filters: AgentFilters) -> list[ColumnElement[bool]]:
    table = AgentTable
    conditions = [
        table.status == _ACTIVE,
        scope.condition(
            ResourceType.AGENT, id_column=cast(table.id, String), owner_column=table.owner_id
        ),
    ]
    # 名称存的是 NFC，查询词也转成 NFC；不分大小写
    query = unicodedata.normalize("NFC", filters.q or "").strip()
    if query:
        conditions.append(table.name.ilike(_contains_pattern(query), escape=LIKE_ESCAPE))
    if filters.kind is not None:
        conditions.append(table.kind == filters.kind.value)
    if filters.published is not None:
        published = table.current_version_id.is_not(None)
        conditions.append(published if filters.published else table.current_version_id.is_(None))
    return conditions


async def list_agents(
    session: AsyncSession,
    scope: VisibleScope,
    filters: AgentFilters,
    *,
    cursor: str | None,
    limit: int,
) -> RowPage[AgentTable]:
    """按 (updated_at, id) 倒序键集翻页；可见范围拼进查询，总数和分页才准。"""
    table = AgentTable
    conditions = _filter_conditions(scope, filters)
    total, capped = await capped_count(session, select(table.id).where(*conditions))
    stmt = select(table).where(*conditions)
    if cursor is not None:
        at, after_id = _parse_agent_cursor(cursor)
        boundary = keyset_after(table.updated_at.expression, table.id.expression, at, after_id)
        stmt = stmt.where(boundary)
    stmt = stmt.order_by(table.updated_at.desc(), table.id.desc()).limit(limit + 1)
    rows = list((await session.execute(stmt)).scalars().all())
    return RowPage(rows[:limit], len(rows) > limit, total, capped)


# ---------------------------------------------------------------- 版本


async def get_versions(
    session: AsyncSession, version_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, AgentVersionTable]:
    """列表、详情要的当前版本，一次 IN 查询。"""
    wanted = set(version_ids)
    if not wanted:
        return {}
    stmt = select(AgentVersionTable).where(AgentVersionTable.id.in_(wanted))
    rows = (await session.execute(stmt)).scalars().all()
    return {row.id: row for row in rows}


async def get_version(
    session: AsyncSession, agent_id: uuid.UUID, version_id: uuid.UUID
) -> AgentVersionTable | None:
    """版本必须属于这个智能体：别的智能体的版本按不存在处理。"""
    stmt = select(AgentVersionTable).where(
        AgentVersionTable.id == version_id, AgentVersionTable.agent_id == agent_id
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_max_version(session: AsyncSession, agent_id: uuid.UUID) -> int:
    """还没有版本时为 0。调用方已锁住智能体行，唯一索引兜底。"""
    stmt = select(func.max(AgentVersionTable.version)).where(AgentVersionTable.agent_id == agent_id)
    return int((await session.execute(stmt)).scalar_one_or_none() or 0)


async def add_version(session: AsyncSession, row: AgentVersionTable) -> None:
    session.add(row)
    await session.flush()


def version_cursor(row: AgentVersionTable) -> str:
    return encode_cursor(CursorPayload(sort_value=str(row.version), id=str(row.id)))


def _parse_version_cursor(cursor: str) -> int:
    payload = decode_cursor(cursor)
    try:
        return int(payload.sort_value)
    except ValueError as exc:
        raise invalid_cursor() from exc


async def list_versions(
    session: AsyncSession, agent_id: uuid.UUID, *, cursor: str | None, limit: int
) -> RowPage[AgentVersionTable]:
    """新的在前：version 在一个智能体里唯一且递增，单键翻页就够。"""
    table = AgentVersionTable
    conditions = [table.agent_id == agent_id]
    total, capped = await capped_count(session, select(table.id).where(*conditions))
    stmt = select(table).where(*conditions)
    if cursor is not None:
        stmt = stmt.where(table.version < _parse_version_cursor(cursor))
    stmt = stmt.order_by(table.version.desc()).limit(limit + 1)
    rows = list((await session.execute(stmt)).scalars().all())
    return RowPage(rows[:limit], len(rows) > limit, total, capped)


# ---------------------------------------------------------------- IAM 解析器用


async def get_owner_and_name(session: AsyncSession, agent_id: uuid.UUID) -> tuple[str, str] | None:
    stmt = select(AgentTable.owner_id, AgentTable.name).where(
        AgentTable.id == agent_id, AgentTable.status == _ACTIVE
    )
    row = (await session.execute(stmt)).one_or_none()
    return None if row is None else (row.owner_id, row.name)


async def set_owner(session: AsyncSession, agent_id: uuid.UUID, new_owner_id: str) -> None:
    stmt = (
        update(AgentTable)
        .where(AgentTable.id == agent_id)
        .values(owner_id=new_owner_id, updated_at=func.now())
    )
    await session.execute(stmt)


async def count_owned_agents(session: AsyncSession, owner_id: str) -> int:
    stmt = (
        select(func.count())
        .select_from(AgentTable)
        .where(AgentTable.owner_id == owner_id, AgentTable.status == _ACTIVE)
    )
    return int((await session.execute(stmt)).scalar_one())


async def set_owner_for_all(
    session: AsyncSession, owner_id: str, new_owner_id: str
) -> list[uuid.UUID]:
    """已删除的也一起转：行还在，所有者不该指向已删除的用户。"""
    stmt = (
        update(AgentTable)
        .where(AgentTable.owner_id == owner_id)
        .values(owner_id=new_owner_id, updated_at=func.now())
        .returning(AgentTable.id)
    )
    return list((await session.execute(stmt)).scalars().all())


# ---------------------------------------------------------------- 模型引用用

# RetrievalOptions 里另选模型的两个字段：智能体节点在 knowledge.options，知识检索节点在 options
RETRIEVAL_MODEL_FIELDS = ("rerank_model_or_route", "query_model_or_route")


def _graph_mentions(graph: Any, targets: Collection[str]) -> ColumnElement[bool]:
    """图里任一节点引用了 targets 之一：JSONB 包含查询，每个目标六个条件。

    节点选的模型、备用模型，以及检索参数里另选的重排、查询改写模型（两处各两个字段）。
    """
    clauses: list[ColumnElement[bool]] = []
    for target in sorted(targets):
        clauses.append(
            graph.contains({"nodes": [{"config": {"model": {"model_or_route": target}}}]})
        )
        clauses.append(graph.contains({"nodes": [{"config": {"fallback_models": [target]}}]}))
        for field in RETRIEVAL_MODEL_FIELDS:
            clauses.append(graph.contains({"nodes": [{"config": {"options": {field: target}}}]}))
            clauses.append(
                graph.contains({"nodes": [{"config": {"knowledge": {"options": {field: target}}}}]})
            )
    return or_(*clauses)


async def find_drafts_referencing(
    session: AsyncSession, targets: Collection[str]
) -> Sequence[tuple[uuid.UUID, str, dict[str, Any]]]:
    """未删除的智能体里，草稿引用了 targets 的：(id, 名称, 草稿)。"""
    table = AgentTable
    stmt = select(table.id, table.name, table.draft).where(
        table.status == _ACTIVE, _graph_mentions(table.draft, targets)
    )
    rows = (await session.execute(stmt)).all()
    return [(row.id, row.name, row.draft) for row in rows]


async def find_current_versions_referencing(
    session: AsyncSession, targets: Collection[str]
) -> Sequence[tuple[uuid.UUID, str, dict[str, Any]]]:
    """未删除的智能体里，当前版本的图引用了 targets 的：(智能体 id, 名称, 版本的图)。"""
    agent, version = AgentTable, AgentVersionTable
    graph = version.snapshot["graph"]
    stmt = (
        select(agent.id, agent.name, graph.label("graph"))
        .join(version, version.id == agent.current_version_id)
        .where(agent.status == _ACTIVE, _graph_mentions(graph, targets))
    )
    rows = (await session.execute(stmt)).all()
    return [(row.id, row.name, row.graph) for row in rows]


async def get_agent_names(
    session: AsyncSession, agent_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """用量分组取名称：已删除的智能体也有历史用量，一并返回。"""
    if not agent_ids:
        return {}
    stmt = select(AgentTable.id, AgentTable.name).where(AgentTable.id.in_(set(agent_ids)))
    rows = (await session.execute(stmt)).all()
    return {row.id: row.name for row in rows}


# ---------------------------------------------------------------- 子流程、智能体工具用（M2.4）


@dataclass(frozen=True, slots=True)
class AgentHead:
    """智能体的基本信息，不含草稿：子流程的校验、输入输出只要这些（第 28.4 节）。"""

    id: uuid.UUID
    name: str
    description: str
    kind: str
    owner_id: str
    current_version_id: uuid.UUID | None


_HEAD_COLUMNS = (
    AgentTable.id,
    AgentTable.name,
    AgentTable.description,
    AgentTable.kind,
    AgentTable.owner_id,
    AgentTable.current_version_id,
)


def _head(row: Any) -> AgentHead:
    return AgentHead(
        id=row.id,
        name=row.name,
        description=row.description,
        kind=row.kind,
        owner_id=row.owner_id,
        current_version_id=row.current_version_id,
    )


async def get_agent_heads(
    session: AsyncSession, agent_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, AgentHead]:
    """未删除的智能体的基本信息，一次 IN 查询（运行时复查用，不取版本）。"""
    wanted = set(agent_ids)
    if not wanted:
        return {}
    stmt = select(*_HEAD_COLUMNS).where(AgentTable.id.in_(wanted), AgentTable.status == _ACTIVE)
    rows = (await session.execute(stmt)).all()
    return {row.id: _head(row) for row in rows}


async def get_agents_with_current(
    session: AsyncSession, agent_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, tuple[AgentHead, AgentVersionTable | None]]:
    """未删除的智能体和各自的当前版本，左连接一次查询；没发布过的版本为 None。"""
    wanted = set(agent_ids)
    if not wanted:
        return {}
    version = AgentVersionTable
    stmt = (
        select(version, *_HEAD_COLUMNS)
        .select_from(AgentTable)
        .outerjoin(version, version.id == AgentTable.current_version_id)
        .where(AgentTable.id.in_(wanted), AgentTable.status == _ACTIVE)
    )
    rows = (await session.execute(stmt)).all()
    return {row.id: (_head(row), row[0]) for row in rows}


async def get_versions_of_active_agents(
    session: AsyncSession, version_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, tuple[AgentVersionTable, AgentHead]]:
    """按版本 id 取版本和它的智能体，一次查询；已删除的智能体的版本不返回。"""
    wanted = set(version_ids)
    if not wanted:
        return {}
    version = AgentVersionTable
    stmt = (
        select(version, *_HEAD_COLUMNS)
        .join(AgentTable, AgentTable.id == version.agent_id)
        .where(version.id.in_(wanted), AgentTable.status == _ACTIVE)
    )
    rows = (await session.execute(stmt)).all()
    return {row[0].id: (row[0], _head(row)) for row in rows}


async def get_version_agent_ids(
    session: AsyncSession, version_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """版本 id → 智能体 id，不管智能体删没删：调用链判环只看 id，复查只看版本在不在。"""
    wanted = set(version_ids)
    if not wanted:
        return {}
    version = AgentVersionTable
    stmt = select(version.id, version.agent_id).where(version.id.in_(wanted))
    rows = (await session.execute(stmt)).all()
    return {row.id: row.agent_id for row in rows}
