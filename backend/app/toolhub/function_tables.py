"""函数工具的草稿和版本两张表（docs/design/executor-v1.md 10.1）。迁移 0012 建表，约束名和这里一致。

函数工具本身仍是 installed_tool 的一行（type = 'function'），它唯一的操作是 tool_operation 的一行，
定义取当前版本。草稿每个工具一行，改草稿不影响线上；发布时把草稿复制成一个版本，
installed_tool.current_version_id 指向它。草稿、版本都随工具删（CASCADE）。

current_version_id 不设外键：版本表引用工具表，反过来再引用就成了环；指向的版本一定属于这个工具，
由服务层保证（回滚时按 (tool_id, id) 查版本）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final

from sqlalchemy import (
    CHAR,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin, VersionedMixin
from app.core.utils import utcnow
from app.core.utils.ids import new_prefixed_id
from app.toolhub.tables import ID_MAX_LENGTH, NOTE_MAX_LENGTH, NULLABLE_JSONB

FUNCTION_VERSION_ID_PREFIX = "fnv"

# 操作名（10.1）：第一次发布后不能改；转成给模型的函数名时前面再拼绑定的别名
FUNCTION_OPERATION_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
FUNCTION_OPERATION_MAX_LENGTH = 64
FUNCTION_DESCRIPTION_MAX_LENGTH = 1024
FUNCTION_SOURCE_MAX_BYTES = 256 * 1024
FUNCTION_NOTE_MAX_LENGTH = NOTE_MAX_LENGTH
FUNCTION_DOMAINS_MAX = 20
# 资源档（executor-v1.md 5.2），和 executor 的 MEMORY_TIERS_MB 一致
FUNCTION_MEMORY_TIERS_MB = (256, 512, 1024)
FUNCTION_MEMORY_DEFAULT_MB: Final = 256
SHA256_HEX_LENGTH = 64

_MEMORY_CHECK = f"memory_mb IN ({', '.join(str(mb) for mb in FUNCTION_MEMORY_TIERS_MB)})"
# 不是数组时 jsonb_array_length 会直接报错，所以用 CASE 先判类型
_DOMAINS_CHECK = (
    "CASE WHEN jsonb_typeof(allowed_domains) <> 'array' THEN false "
    f"ELSE jsonb_array_length(allowed_domains) <= {FUNCTION_DOMAINS_MAX} END"
)


def _function_checks() -> tuple[CheckConstraint, ...]:
    """草稿和版本共有的列：两张表各建一份同名（表名不同）的约束。"""
    return (
        CheckConstraint(f"operation ~ '{FUNCTION_OPERATION_PATTERN}'", name="operation"),
        CheckConstraint(f"octet_length(source) <= {FUNCTION_SOURCE_MAX_BYTES}", name="source"),
        CheckConstraint("jsonb_typeof(input_schema) = 'object'", name="input_schema"),
        CheckConstraint(
            "output_schema IS NULL OR jsonb_typeof(output_schema) = 'object'", name="output_schema"
        ),
        CheckConstraint("jsonb_typeof(config_schema) = 'object'", name="config_schema"),
        CheckConstraint(_DOMAINS_CHECK, name="allowed_domains"),
        CheckConstraint(_MEMORY_CHECK, name="memory_mb"),
    )


class _FunctionColumns:
    """草稿和版本共有的列（10.1）：发布时从草稿原样复制。"""

    operation: Mapped[str] = mapped_column(String(FUNCTION_OPERATION_MAX_LENGTH), nullable=False)
    description: Mapped[str] = mapped_column(
        String(FUNCTION_DESCRIPTION_MAX_LENGTH), nullable=False, default=""
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    input_schema: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # 为空时只要求结果是对象
    output_schema: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSONB, nullable=True)
    config_schema: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # 小写 punycode 的主机名或一级通配（6.3）；为空时完全断网
    allowed_domains: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    memory_mb: Mapped[int] = mapped_column(
        Integer, nullable=False, default=FUNCTION_MEMORY_DEFAULT_MB
    )
    # 默认有副作用，和 MCP 操作一样：为 true 时调用一律要确认
    side_effect: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class ToolFunctionDraftTable(_FunctionColumns, Base, TimestampMixin, VersionedMixin):
    """每个函数工具一行。version 是乐观锁（PUT 带 If-Match）。"""

    __tablename__ = "tool_function_draft"
    __table_args__ = _function_checks()

    tool_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH),
        ForeignKey("installed_tool.id", ondelete="CASCADE"),
        primary_key=True,
    )
    updated_by: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)


class ToolFunctionVersionTable(_FunctionColumns, Base):
    """发布出来的版本，建好后不再改。number 从 1 起，工具内递增。"""

    __tablename__ = "tool_function_version"
    __table_args__ = (
        UniqueConstraint("tool_id", "number", name="uq_tool_function_version_tool_number"),
        CheckConstraint("number >= 1", name="number"),
        CheckConstraint(f"source_sha256 ~ '^[0-9a-f]{{{SHA256_HEX_LENGTH}}}$'", name="sha256"),
        CheckConstraint("jsonb_typeof(analysis) = 'object'", name="analysis"),
        *_function_checks(),
    )

    id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH),
        primary_key=True,
        default=lambda: new_prefixed_id(FUNCTION_VERSION_ID_PREFIX),
    )
    tool_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("installed_tool.id", ondelete="CASCADE"), nullable=False
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    source_sha256: Mapped[str] = mapped_column(CHAR(SHA256_HEX_LENGTH), nullable=False)
    # 发布时 analyze 的结果（executor 的 Analysis 转成的对象）
    analysis: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    note: Mapped[str | None] = mapped_column(String(FUNCTION_NOTE_MAX_LENGTH), nullable=True)
    created_by: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
