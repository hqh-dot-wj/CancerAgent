"""工具的读写（docs/design/toolhub-v1.md 2.1、2.2、3.3、3.4、7.3，归 B1）。

- 列表按 (created_at, id) 倒序键集翻页，可见范围拼进查询，总数和分页才准；名称包含匹配不分大小写，
  LIKE 的通配符按字面匹配；
- tool_operation 的上游定义（current_*、position、warnings、*_seen_at）由注册和同步写；同步改之前
  用 lock_operations 锁住这个工具的操作行，和复核（repo/operations.py 的 lock_operation）互斥；
- 删工具：先删它的绑定（tool_binding 的外键是 RESTRICT，绑定的操作随绑定级联删），操作随工具级联删；
- 定时同步：claim_due_tools 用 FOR UPDATE SKIP LOCKED 取到期的工具，同一事务里把 next_sync_at
  推到租约结束，提交后别的 worker 就取不到了；之后每个工具各自一个事务同步。
"""

from __future__ import annotations

import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus

from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.pagination import (
    CursorPayload,
    capped_count,
    decode_cursor,
    encode_cursor,
    keyset_after,
)
from app.iam.permissions import ResourceType
from app.iam.visibility import VisibleScope
from app.toolhub.enums import ReviewStatus, ToolStatus, ToolType
from app.toolhub.tables import InstalledToolTable, ToolBindingTable, ToolOperationTable

__all__ = [
    "OperationCounts",
    "ToolFilters",
    "ToolPage",
    "add_tool",
    "claim_due_tools",
    "count_operations",
    "delete_tool",
    "get_tool",
    "is_name_taken",
    "list_operations",
    "list_other_tool_names",
    "list_tool_bindings",
    "list_tools",
    "lock_operations",
    "lock_tool",
    "tool_cursor",
]

LIKE_ESCAPE = "\\"
# 可疑提示要比对的别的工具名，最多取这么多个
TOOL_NAMES_SCANNED_MAX = 500
_T = InstalledToolTable
_O = ToolOperationTable
_B = ToolBindingTable
_PENDING_STATUSES = (ReviewStatus.PENDING.value, ReviewStatus.CHANGED.value)


@dataclass(frozen=True, slots=True)
class ToolFilters:
    q: str | None = None
    status: ToolStatus | None = None
    tool_type: ToolType | None = None


@dataclass(frozen=True, slots=True)
class ToolPage:
    rows: list[InstalledToolTable]
    next_cursor: str | None
    has_more: bool
    total: int
    total_capped: bool


@dataclass(frozen=True, slots=True)
class OperationCounts:
    usable: int = 0  # 启用着的、复核通过的
    pending: int = 0  # 启用着的、待复核或已变更的


def _invalid_cursor() -> AppError:
    """游标能解码、但排序键不合法：和 core 的 decode_cursor 报同样的错。"""
    return AppError(
        status_code=HTTPStatus.BAD_REQUEST,
        code="INVALID_CURSOR",
        title="分页游标无效",
        detail="无法解析请求传入的分页 cursor 参数",
    )


def tool_cursor(row: InstalledToolTable) -> str:
    return encode_cursor(CursorPayload(sort_value=row.created_at.isoformat(), id=row.id))


def _parse_cursor(cursor: str) -> tuple[datetime, str]:
    payload = decode_cursor(cursor)
    try:
        at = datetime.fromisoformat(payload.sort_value)
    except ValueError as exc:
        raise _invalid_cursor() from exc
    return (at if at.tzinfo is not None else at.replace(tzinfo=UTC)), payload.id


def _contains_pattern(query: str) -> str:
    """LIKE 的包含匹配，转义 \\ % _：用户输入只按字面匹配。"""
    escaped = query.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
    escaped = escaped.replace("%", f"{LIKE_ESCAPE}%").replace("_", f"{LIKE_ESCAPE}_")
    return f"%{escaped}%"


def _conditions(scope: VisibleScope, filters: ToolFilters) -> list[ColumnElement[bool]]:
    conditions = [scope.condition(ResourceType.TOOL, id_column=_T.id, owner_column=None)]
    # 名称存的是 NFC，查询词也转成 NFC；不分大小写
    query = unicodedata.normalize("NFC", filters.q or "").strip()
    if query:
        conditions.append(_T.name.ilike(_contains_pattern(query), escape=LIKE_ESCAPE))
    if filters.status is not None:
        conditions.append(_T.status == filters.status.value)
    if filters.tool_type is not None:
        conditions.append(_T.type == filters.tool_type.value)
    return conditions


async def list_tools(
    session: AsyncSession,
    scope: VisibleScope,
    filters: ToolFilters,
    *,
    cursor: str | None,
    limit: int,
) -> ToolPage:
    conditions = _conditions(scope, filters)
    total, capped = await capped_count(session, select(_T.id).where(*conditions))
    stmt = select(_T).where(*conditions)
    if cursor is not None:
        at, after_id = _parse_cursor(cursor)
        stmt = stmt.where(keyset_after(_T.created_at.expression, _T.id.expression, at, after_id))
    stmt = stmt.order_by(_T.created_at.desc(), _T.id.desc()).limit(limit + 1)
    rows = list((await session.execute(stmt)).scalars().all())
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = tool_cursor(page[-1]) if has_more and page else None
    return ToolPage(page, next_cursor, has_more, total, capped)


async def count_operations(
    session: AsyncSession, tool_ids: Collection[str]
) -> dict[str, OperationCounts]:
    """每个工具可调用的、待复核的操作数，一次分组查询；没有操作的工具不出现。"""
    ids = sorted(set(tool_ids))
    if not ids:
        return {}
    usable = func.count().filter(_O.enabled, _O.review_status == ReviewStatus.APPROVED.value)
    pending = func.count().filter(_O.enabled, _O.review_status.in_(_PENDING_STATUSES))
    stmt = select(_O.tool_id, usable, pending).where(_O.tool_id.in_(ids)).group_by(_O.tool_id)
    rows = (await session.execute(stmt)).all()
    return {tool_id: OperationCounts(int(used), int(waiting)) for tool_id, used, waiting in rows}


async def get_tool(session: AsyncSession, tool_id: str) -> InstalledToolTable | None:
    return await session.get(_T, tool_id)


async def lock_tool(session: AsyncSession, tool_id: str) -> InstalledToolTable | None:
    """SELECT … FOR UPDATE：改设置、换连接、启停、删除、写同步结果之前调，读到的是最新的行。"""
    stmt = (
        select(_T)
        .where(_T.id == tool_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def is_name_taken(session: AsyncSession, name: str, *, exclude_id: str | None = None) -> bool:
    """先查一次给出 409；并发的重名由唯一约束兜底。"""
    stmt = select(_T.id).where(_T.name == name)
    if exclude_id is not None:
        stmt = stmt.where(_T.id != exclude_id)
    return (await session.execute(stmt.limit(1))).first() is not None


async def list_other_tool_names(
    session: AsyncSession, *, exclude_id: str | None
) -> tuple[str, ...]:
    """别的工具的名字（可疑提示「提到别的工具名」用），按名字排，最多 500 个。"""
    stmt = select(_T.name).order_by(_T.name).limit(TOOL_NAMES_SCANNED_MAX)
    if exclude_id is not None:
        stmt = stmt.where(_T.id != exclude_id)
    return tuple((await session.execute(stmt)).scalars().all())


def add_tool(
    session: AsyncSession, tool: InstalledToolTable, operations: Sequence[ToolOperationTable]
) -> None:
    """注册：工具和操作一起加入会话，由调用方 flush。"""
    session.add(tool)
    session.add_all(operations)


async def list_operations(session: AsyncSession, tool_id: str) -> list[ToolOperationTable]:
    stmt = select(_O).where(_O.tool_id == tool_id).order_by(_O.position, _O.name)
    return list((await session.execute(stmt)).scalars().all())


async def lock_operations(session: AsyncSession, tool_id: str) -> list[ToolOperationTable]:
    """同步写定义之前锁住这个工具的全部操作行；复核在这之间提交的，这里读到的是复核后的。"""
    stmt = (
        select(_O)
        .where(_O.tool_id == tool_id)
        .order_by(_O.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return list((await session.execute(stmt)).scalars().all())


async def list_tool_bindings(session: AsyncSession, tool_id: str) -> list[ToolBindingTable]:
    """工具的全部绑定，按创建时间排。"""
    stmt = select(_B).where(_B.tool_id == tool_id).order_by(_B.created_at, _B.id)
    return list((await session.execute(stmt)).scalars().all())


def _rowcount(result: object) -> int:
    return int(result.rowcount) if isinstance(result, CursorResult) else 0


async def delete_tool(session: AsyncSession, tool: InstalledToolTable) -> int:
    """删工具：先删绑定，再删工具（操作随工具级联删）；返回删了几个绑定。"""
    result = await session.execute(
        delete(_B).where(_B.tool_id == tool.id).execution_options(synchronize_session=False)
    )
    await session.delete(tool)
    await session.flush()
    return _rowcount(result)


async def claim_due_tools(
    session: AsyncSession, *, now: datetime, lease_until: datetime, limit: int
) -> list[str]:
    """取到期的启用工具（最早到期的在前），并把它们的 next_sync_at 推到 lease_until。

    别的 worker 正锁着的行跳过（SKIP LOCKED）；调用方提交后再逐个同步。同步成功或失败都会
    重写 next_sync_at，进程中途退出的，租约到了会被再取到。
    """
    stmt = (
        select(_T.id)
        .where(_T.status == ToolStatus.ENABLED.value, _T.next_sync_at <= now)
        .order_by(_T.next_sync_at, _T.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    ids = list((await session.execute(stmt)).scalars().all())
    if ids:
        await session.execute(
            update(_T)
            .where(_T.id.in_(ids))
            .values(next_sync_at=lease_until)
            .execution_options(synchronize_session=False)
        )
    return ids
