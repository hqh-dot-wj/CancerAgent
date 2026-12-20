"""所有业务模块共享的 Pydantic 基础 Schema 约定。"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, field_validator


class BaseSchema(BaseModel):
    """统一请求/响应基类：支持 ORM 属性读取、首尾去空白与统一 UTC 时间。

    时间在校验阶段归一为带时区的 UTC（不带时区的按 UTC 处理），JSON 输出形如 2026-12-20T10:00:00Z。
    不用通配的 field_serializer：序列化器的返回类型会顶替字段类型，OpenAPI 响应 schema 因此丢掉
    全部字段类型，前端生成的类型全成了 unknown。
    """

    model_config = ConfigDict(
        from_attributes=True,
        str_strip_whitespace=True,
        populate_by_name=True,
    )

    @field_validator("*", mode="after")
    @classmethod
    def _normalize_datetime(cls, value: object) -> object:
        if isinstance(value, datetime):
            return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return value
