"""智能体与版本的表（docs/design/agent-v1.md 第 11.1、11.2 节）。

- agent 存草稿和当前版本的指针。只软删除：status = deleted 后解析器当作不存在。
- agent_version 是发布时编译的快照，不可变：仓储里没有更新函数，迁移 0010 另加
  BEFORE UPDATE 触发器，有更新就直接报错。
- 两张表互相引用。current_version_id 的外键：
  - use_alter：建表时先建两张表再补上；
  - 延迟到提交时检查：没有 relationship 时 ORM 按类名排 flush 顺序，同一次 flush 里新建版本、
    改指针，会先 UPDATE agent，立即检查的外键就会报错；
  - 不带 ondelete：版本还被当前指针指着时删不掉。
- agent_version.agent_id 随智能体删除，只在以后硬删除时才会用到。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.agent.enums import AgentKind, AgentStatus
from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin

# draft_hash、graph_hash：去掉 layout 后规范化 JSON 的 SHA-256 十六进制串（dsl/canonical.py）
GRAPH_HASH_LENGTH = 64


def _in(column: str, values: type[StrEnum]) -> str:
    """枚举取值写成 CHECK 约束，库里不会出现代码不认识的值。"""
    quoted = ", ".join(f"'{member.value}'" for member in values)
    return f"{column} IN ({quoted})"


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


class AgentTable(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "agent"
    __table_args__ = (
        CheckConstraint(_in("kind", AgentKind), name="kind"),
        CheckConstraint(_in("status", AgentStatus), name="status"),
        CheckConstraint("draft_revision >= 1", name="draft_revision"),
        Index("ix_agent_owner_id", "owner_id"),
        # 列表：按状态过滤，updated_at 倒序，id 是游标的第二键
        Index("ix_agent_status_updated", "status", text("updated_at DESC"), "id"),
    )

    name: Mapped[str] = mapped_column(String(50), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=AgentStatus.ACTIVE.value
    )
    draft: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # ETag 由它生成：从 1 开始，保存、覆盖草稿各加 1
    draft_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    draft_hash: Mapped[str] = mapped_column(CHAR(GRAPH_HASH_LENGTH), nullable=False)
    # 新建时就是创建人和创建时间
    draft_updated_by: Mapped[str] = mapped_column(String(64), nullable=False)
    draft_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agent_version.id", use_alter=True, deferrable=True, initially="DEFERRED"),
        nullable=True,
    )


class AgentVersionTable(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "agent_version"
    __table_args__ = (
        CheckConstraint("version >= 1", name="version"),
        # 发布时取已有的最大值加 1；发布先锁智能体这一行，唯一索引兜底
        Index("uq_agent_version_agent_version", "agent_id", "version", unique=True),
    )

    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("agent.id", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    graph_hash: Mapped[str] = mapped_column(CHAR(GRAPH_HASH_LENGTH), nullable=False)
    note: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    published_by: Mapped[str] = mapped_column(String(64), nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
