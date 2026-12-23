"""运行、步骤和产出文件的表（docs/design/agent-v1.md 第 11.3、11.4 节；store-v1.md 10.5）。

- runtime 不 import agent 的表（import-linter 契约）：指向 agent、agent_version 的外键写成字符串，
  解析时要求这两张表已经注册进同一份元数据。api、worker 经 app.agent.service 会导入它们；
  只导入本模块的脚本和测试要先导入 app.agent.tables，否则 flush、create_all 时报
  NoReferencedTableError。
- 这两个外键不带 ondelete：智能体只软删除、版本不可变；以后要硬删除，先经 runtime 删掉运行。
- 父运行、沿用的运行、父步骤不建外键：清理按批删除，被沿用的老运行可能先删掉；
  步骤是缓冲写入的，子步骤可能比父步骤先落库。
- 错误码不写 CHECK，错误说明不限长：码表按里程碑增长，记录失败的写入不能再因为约束失败。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.agent.enums import AgentKind
from app.core.database import Base, UUIDPrimaryKeyMixin
from app.core.utils.ids import new_prefixed_id
from app.runtime.enums import DebugMode, RunStatus, StepStatus

RUN_FILE_ID_PREFIX = "rf"
# 列宽。文件名是相对 outputs/ 的路径，长度由 executor 限制
FILE_ID_MAX_LENGTH = 64
FILE_NAME_MAX_LENGTH = 512
MIME_TYPE_MAX_LENGTH = 255
OBJECT_KEY_MAX_LENGTH = 512
SHA256_LENGTH = 64

_RUNNING = RunStatus.RUNNING.value
_PAUSED = RunStatus.PAUSED.value

# 只约束正式运行：一定有版本，不带调试的字段。调试运行不约束版本（M2.4 的子运行可能有）
_FORMAL_RUN_FIELDS = (
    "debug OR (agent_version_id IS NOT NULL AND debug_session_id IS NULL "
    "AND debug_mode IS NULL AND debug_node_id IS NULL AND base_run_id IS NULL)"
)


def _in(column: str, values: type[StrEnum]) -> str:
    """枚举取值写成 CHECK 约束，库里不会出现代码不认识的值。"""
    quoted = ", ".join(f"'{member.value}'" for member in values)
    return f"{column} IN ({quoted})"


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


class RunTable(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "run"
    __table_args__ = (
        CheckConstraint(_in("kind", AgentKind), name="kind"),
        CheckConstraint(_in("status", RunStatus), name="status"),
        CheckConstraint(_in("debug_mode", DebugMode), name="debug_mode"),
        CheckConstraint(_FORMAL_RUN_FIELDS, name="debug_fields"),
        # 巡检按 heartbeat_at 找失联的运行：改成 running 的同一条语句里就要写上心跳
        CheckConstraint(
            f"status <> '{_RUNNING}' OR heartbeat_at IS NOT NULL", name="running_heartbeat"
        ),
        Index("ix_run_agent_created", "agent_id", text("created_at DESC")),
        Index(
            "ix_run_creator_session_created",
            "created_by",
            "debug_session_id",
            text("created_at DESC"),
        ),
        Index(
            "ix_run_heartbeat_running",
            "heartbeat_at",
            postgresql_where=text(f"status = '{_RUNNING}'"),
        ),
        Index(
            "ix_run_pending_deadline_paused",
            "pending_deadline_at",
            postgresql_where=text(f"status = '{_PAUSED}'"),
        ),
    )

    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent.id"), nullable=False
    )
    # 调试运行为空：临时快照存在 state.snapshot
    agent_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_version.id"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    debug: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    debug_session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    parent_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    message_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    inputs: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # 对话型：各回复节点全文的拼接；任务型：结束节点的输出
    answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    outputs: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    state: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_node_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 待处理项里最早的截止时间
    pending_deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 接口里叫 mode、node_id、base_run_id
    debug_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    debug_node_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    base_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RunStepTable(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "run_step"
    __table_args__ = (
        CheckConstraint(_in("status", StepStatus), name="status"),
        CheckConstraint("attempt >= 1", name="attempt"),
        CheckConstraint("iteration_index >= 0", name="iteration_index"),
        Index("ix_run_step_run_started", "run_id", "started_at"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("run.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[str] = mapped_column(String(64), nullable=False)
    node_type: Mapped[str] = mapped_column(String(64), nullable=False)
    # 只有容器内的节点有：每轮一行
    parent_step_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    iteration_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 重试不另起一行
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # 脱敏后保存，各不超过 runtime_step_io_max_bytes，超出截断并标 truncated
    input: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RunFileTable(Base):
    """节点从技能工作区取出的产出文件（store-v1.md 10.5）；对象在 runs/{run_id}/files/{id}。

    - 对象先写、行后记：没有行的对象不会被引用；
    - run_id 不建外键：运行可能先被清理，行要留到对象删掉以后，否则没人知道该删哪些对象；
    - 到了 expires_at 删对象、写 purged_at，行留着：下载时能说清是过期，不是不存在；运行也没了的，
      连行一起删。
    """

    __tablename__ = "run_file"
    __table_args__ = (
        CheckConstraint("size >= 0", name="size"),
        Index("ix_run_file_run", "run_id"),
        Index("ix_run_file_expires", "expires_at", postgresql_where=text("purged_at IS NULL")),
    )

    id: Mapped[str] = mapped_column(
        String(FILE_ID_MAX_LENGTH),
        primary_key=True,
        default=lambda: new_prefixed_id(RUN_FILE_ID_PREFIX),
    )
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    step_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(FILE_NAME_MAX_LENGTH), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(MIME_TYPE_MAX_LENGTH), nullable=False)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR(SHA256_LENGTH), nullable=False)
    object_key: Mapped[str] = mapped_column(String(OBJECT_KEY_MAX_LENGTH), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
