"""各模块的表共用的列写法。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.ids import utcnow

SHA256_HEX_LENGTH = 64
EMAIL_MAX_LENGTH = 254
NAME_MAX_LENGTH = 64
NAMESPACE_MAX_LENGTH = 100
PACKAGE_ID_MAX_LENGTH = 165
VERSION_MAX_LENGTH = 64
NOTE_MAX_LENGTH = 500
COMMENT_MAX_LENGTH = 2000
OBJECT_KEY_MAX_LENGTH = 512

# 可空的 JSONB 列：Python 的 None 存成 SQL 的 NULL，不是 JSON 的 null
NULLABLE_JSONB = JSONB(none_as_null=True)


def one_of(column: str, values: type[StrEnum]) -> str:
    """枚举取值写成 CHECK 约束，库里不会出现代码不认识的值。"""
    quoted = ", ".join(f"'{member.value}'" for member in values)
    return f"{column} IN ({quoted})"


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )
