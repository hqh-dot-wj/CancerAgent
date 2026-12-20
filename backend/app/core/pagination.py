"""游标分页通用编解码与响应模型（对齐 docs/architecture.md 附录 B）。"""

from __future__ import annotations

import base64
import json
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, Select, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError

TOTAL_COUNT_CAP = 10000


class CursorPayload(BaseModel):
    """不透明游标内部载荷：按排序键（如 created_at + id）稳定翻页。"""

    sort_value: str
    id: str


class CursorPage[T](BaseModel):
    """统一游标分页响应结构。"""

    items: list[T]
    next_cursor: str | None = Field(default=None, description="下一页游标，无更多数据时为 null")
    has_more: bool = Field(default=False, description="是否还有更多记录")
    total: int | None = Field(default=None, description="符合条件的总数，最多数到 10000")
    total_capped: bool = Field(default=False, description="总数超过上限时为 true")


def encode_cursor(payload: CursorPayload) -> str:
    """将游标载荷编码为 URL 安全的无填充 Base64 字符串。"""
    raw = payload.model_dump_json().encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(token: str) -> CursorPayload:
    """解码游标字符串，非法格式直接抛出 RFC 9457 400 错误。"""
    try:
        padding = "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(f"{token}{padding}".encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        return CursorPayload.model_validate(data)
    except Exception as exc:
        raise AppError(
            status_code=400,
            code="INVALID_CURSOR",
            title="分页游标无效",
            detail="无法解析请求传入的分页 cursor 参数",
        ) from exc


def keyset_after(
    sort_column: ColumnElement[Any],
    id_column: ColumnElement[Any],
    sort_value: Any,
    last_id: str,
    *,
    descending: bool = True,
) -> ColumnElement[bool]:
    """键集翻页条件：(排序键, id) 严格排在上一页最后一条之后。

    右侧用普通元组：SQLAlchemy 按左侧各列的类型绑定参数，uuid 主键也能和字符串 id 比较
    （写成 tuple_ 会按 Python 值把 id 绑成 VARCHAR，PostgreSQL 上 uuid < varchar 报错）。
    """
    current = tuple_(sort_column, id_column)
    boundary = (sort_value, last_id)
    return current < boundary if descending else current > boundary


async def capped_count(
    session: AsyncSession, stmt: Select[Any], cap: int = TOTAL_COUNT_CAP
) -> tuple[int, bool]:
    """统计 stmt 的行数，最多数到 cap；返回（数量, 是否超出上限）。"""
    limited = stmt.order_by(None).limit(cap + 1).subquery()
    counted = (await session.execute(select(func.count()).select_from(limited))).scalar_one()
    return min(int(counted), cap), int(counted) > cap
