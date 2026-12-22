"""知识库各列表共用的游标分页：按创建时间倒序的键集翻页、名称模糊匹配。"""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus

from sqlalchemy import ColumnElement, DateTime, literal, select, tuple_
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.errors import AppError
from app.core.pagination import (
    CursorPage,
    CursorPayload,
    capped_count,
    decode_cursor,
    encode_cursor,
)

__all__ = [
    "LIKE_ESCAPE",
    "RowPage",
    "contains_pattern",
    "invalid_cursor",
    "name_filter",
    "newest_first_page",
    "parse_time_cursor",
    "time_cursor",
]

LIKE_ESCAPE = "\\"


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


def invalid_cursor() -> AppError:
    """游标能解码、但排序键不合法时，和 decode_cursor 报同样的错。"""
    return AppError(
        status_code=HTTPStatus.BAD_REQUEST,
        code="INVALID_CURSOR",
        title="分页游标无效",
        detail="无法解析请求传入的分页 cursor 参数",
    )


def time_cursor(created_at: datetime, row_id: uuid.UUID) -> str:
    return encode_cursor(CursorPayload(sort_value=created_at.isoformat(), id=str(row_id)))


def parse_time_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    payload = decode_cursor(cursor)
    try:
        at = datetime.fromisoformat(payload.sort_value)
        row_id = uuid.UUID(payload.id)
    except ValueError as exc:
        raise invalid_cursor() from exc
    return (at if at.tzinfo is not None else at.replace(tzinfo=UTC)), row_id


def contains_pattern(query: str) -> str:
    """LIKE 的包含匹配模式，转义 \\ % _：用户输入只按字面匹配。配合 escape=LIKE_ESCAPE 使用。"""
    escaped = query.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
    escaped = escaped.replace("%", f"{LIKE_ESCAPE}%").replace("_", f"{LIKE_ESCAPE}_")
    return f"%{escaped}%"


def name_filter(column: InstrumentedAttribute[str], q: str | None) -> ColumnElement[bool] | None:
    """不分大小写的包含匹配。名称存的是 NFC，查询词也转成 NFC。"""
    query = unicodedata.normalize("NFC", q or "").strip()
    if not query:
        return None
    return column.ilike(contains_pattern(query), escape=LIKE_ESCAPE)


async def newest_first_page[T](
    session: AsyncSession,
    entity: type[T],
    conditions: Sequence[ColumnElement[bool]],
    *,
    keys: tuple[InstrumentedAttribute[datetime], InstrumentedAttribute[uuid.UUID]],
    cursor: str | None,
    limit: int,
) -> RowPage[T]:
    """按 (created_at, id) 倒序键集翻页；多取 1 条判断 has_more，total 不受游标影响。"""
    created, ident = keys
    total, capped = await capped_count(session, select(ident).where(*conditions))
    stmt = select(entity).where(*conditions)
    if cursor is not None:
        at, after_id = parse_time_cursor(cursor)
        # 右侧显式标类型：id 按 uuid 绑定，才能和 uuid 列做行比较
        boundary = tuple_(
            literal(at, DateTime(timezone=True)), literal(after_id, UUID(as_uuid=True))
        )
        stmt = stmt.where(tuple_(created, ident) < boundary)
    stmt = stmt.order_by(created.desc(), ident.desc()).limit(limit + 1)
    rows = list((await session.execute(stmt)).scalars().all())
    return RowPage(rows[:limit], len(rows) > limit, total, capped)
