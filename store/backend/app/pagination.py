"""游标分页：响应的形状和平台的 CursorPage 相同。"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated, Any

from fastapi import Query
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, SQLColumnExpression, tuple_

from app.errors import StoreError

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
BASE64_GROUP = 4
NUL = "\x00"

PageCursor = Annotated[str | None, Query(description="上一页返回的 next_cursor")]
PageLimit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


class CursorPage[T](BaseModel):
    items: list[T]
    next_cursor: str | None = Field(default=None, description="下一页游标，没有更多时为 null")
    has_more: bool = False
    total: int


def _invalid_cursor() -> StoreError:
    return StoreError(
        status_code=HTTPStatus.BAD_REQUEST, code="INVALID_CURSOR", title="分页游标无效"
    )


def encode_cursor(sort_value: str, row_id: str) -> str:
    raw = json.dumps([sort_value, row_id], ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, str]:
    """(排序值, 行 ID)；解不开，或者拿去查库会出错的，一律 400 INVALID_CURSOR。"""
    try:
        padded = cursor + "=" * (-len(cursor) % BASE64_GROUP)
        sort_value, row_id = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, TypeError, binascii.Error, RecursionError) as exc:
        raise _invalid_cursor() from exc
    if not isinstance(sort_value, str) or not isinstance(row_id, str):
        raise _invalid_cursor()
    if not _is_storable(sort_value + row_id):
        raise _invalid_cursor()
    return sort_value, row_id


def _is_storable(text: str) -> bool:
    """PostgreSQL 的文本里不能有 NUL，也不能有孤立的代理字符（JSON 的转义能写出来）。"""
    try:
        return NUL.encode() not in text.encode()
    except UnicodeEncodeError:
        return False


def decode_time_cursor(cursor: str) -> tuple[datetime, str]:
    """按时间排序的列表用：排序值是带时区的 isoformat()。

    换成 UTC 再拿去查：Python 认的时区偏移，有的 PostgreSQL 不认。
    """
    sort_value, row_id = decode_cursor(cursor)
    try:
        at = datetime.fromisoformat(sort_value)
        if at.tzinfo is None:
            raise _invalid_cursor()
        return at.astimezone(UTC), row_id
    except (ValueError, OverflowError) as exc:
        raise _invalid_cursor() from exc


def keyset_after(
    columns: tuple[SQLColumnExpression[Any], SQLColumnExpression[Any]],
    boundary: tuple[Any, str],
    *,
    descending: bool = True,
) -> ColumnElement[bool]:
    """键集翻页：(排序键, id) 严格排在上一页最后一条之后。"""
    current = tuple_(*columns)
    return current < boundary if descending else current > boundary


def make_page[R, T](
    rows: Sequence[R],
    limit: int,
    total: int,
    *,
    cursor_of: Callable[[R], tuple[str, str]],
    view: Callable[[R], T],
) -> CursorPage[T]:
    """rows 是多取一行（limit + 1）的结果。"""
    shown = rows[:limit]
    more = len(rows) > limit
    next_cursor = encode_cursor(*cursor_of(shown[-1])) if more and shown else None
    return CursorPage[T](
        items=[view(row) for row in shown], next_cursor=next_cursor, has_more=more, total=total
    )
