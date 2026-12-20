"""只追加审计日志：表模型、审计事件与写入接口（对齐 docs/architecture.md 第 7.1、8.2、8.7 节）。

约束：
- audit_log 只允许追加：数据库触发器拒绝 UPDATE / DELETE，业务层不提供修改或删除接口。
- 只记录语义化事件与摘要，绝不记录原始请求体、密码、令牌。
- 成功的业务操作与业务写入同事务记录（AuditSink.record），事务回滚时一起回滚。
- 失败与被拒绝的操作用独立事务记录（record_detached），业务事务回滚也不丢。
- 被拒绝的访问按「操作人 + 接口」每分钟最多记一条（record_denied），防止刷日志。
"""

from __future__ import annotations

import contextvars
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from opentelemetry import trace
from sqlalchemy import DateTime, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.logging import request_id_var

logger = logging.getLogger("app.audit")

DENIAL_THROTTLE_SECONDS = 60
USER_AGENT_MAX_LENGTH = 256


class AuditOutcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    DENIED = "denied"


class ActorType(StrEnum):
    USER = "user"
    ANONYMOUS = "anonymous"
    SYSTEM = "system"


class AuditLogTable(Base):
    """平台全局只追加审计日志表（audit_log）。"""

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_resource_at", "resource_type", "resource_id", "at"),
        Index("ix_audit_log_actor_at", "actor_id", "at"),
        Index("ix_audit_log_at_id", "at", "id"),
        Index("ix_audit_log_action_at", "action", "at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    actor_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ActorType.USER.value, server_default="user"
    )
    actor_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    category: Mapped[str] = mapped_column(
        String(32), nullable=False, default="general", server_default="general"
    )
    outcome: Mapped[str] = mapped_column(
        String(16), nullable=False, default=AuditOutcome.SUCCESS.value, server_default="success"
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    resource_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(USER_AGENT_MAX_LENGTH), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(tz=UTC),
        server_default=func.now(),
    )


@dataclass(frozen=True, slots=True)
class AuditActor:
    """操作人快照：姓名在写入时固化，之后改名或删除不影响历史记录。"""

    actor_id: str | None
    actor_type: ActorType = ActorType.USER
    actor_name: str | None = None
    ip: str | None = None
    user_agent: str | None = None


# 由 IAM 的 current_principal 依赖在鉴权通过后设置；未登录接口（如登录）显式传 actor。
audit_actor_var: contextvars.ContextVar[AuditActor | None] = contextvars.ContextVar(
    "audit_actor", default=None
)


@dataclass(frozen=True, slots=True)
class AuditEvent:
    """一条审计事件。action 用「模块.对象.动作」，category 取 auth / iam / authz / audit 等。"""

    action: str
    category: str
    outcome: AuditOutcome = AuditOutcome.SUCCESS
    resource_type: str | None = None
    resource_id: str | None = None
    resource_name: str | None = None
    summary: Mapping[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    actor: AuditActor | None = None


class AuditSink(Protocol):
    async def record(self, event: AuditEvent) -> None:
        """与业务写入同事务。"""
        ...

    async def record_detached(self, event: AuditEvent) -> None:
        """独立事务写入，失败只记日志不抛出。"""
        ...

    async def record_denied(self, event: AuditEvent, *, throttle_key: str) -> None:
        """独立事务写入，同一 throttle_key 每分钟最多一条。"""
        ...


class _SetNxClient(Protocol):
    async def set(
        self, name: str, value: str, *, ex: int | None = None, nx: bool = False
    ) -> Any: ...


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    if ctx and ctx.is_valid:
        return f"{ctx.trace_id:032x}"
    return None


def build_audit_row(event: AuditEvent, *, request_id: str | None = None) -> AuditLogTable:
    """把事件转换成表记录；未显式给出的操作人、请求号、链路号从当前请求上下文补齐。"""
    actor = event.actor or audit_actor_var.get() or AuditActor(None, ActorType.SYSTEM)
    user_agent = actor.user_agent[:USER_AGENT_MAX_LENGTH] if actor.user_agent else None
    return AuditLogTable(
        actor_id=actor.actor_id,
        actor_type=actor.actor_type.value,
        actor_name=actor.actor_name,
        action=event.action,
        category=event.category,
        outcome=event.outcome.value,
        error_code=event.error_code,
        resource_type=event.resource_type,
        resource_id=event.resource_id,
        resource_name=event.resource_name,
        summary=dict(event.summary),
        ip=actor.ip,
        user_agent=user_agent,
        request_id=request_id or request_id_var.get() or None,
        trace_id=current_trace_id(),
    )


class SqlAuditSink:
    """写入 audit_log。session 为业务事务；session_factory 用于独立事务；redis 用于拒绝日志限流。"""

    def __init__(
        self,
        session: AsyncSession | None,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        redis: _SetNxClient | None = None,
    ) -> None:
        self._session = session
        self._session_factory = session_factory
        self._redis = redis

    async def record(self, event: AuditEvent) -> None:
        if self._session is None:
            await self.record_detached(event)
            return
        self._session.add(build_audit_row(event))

    async def record_detached(self, event: AuditEvent) -> None:
        if self._session_factory is None:
            logger.error("审计独立事务不可用，事件未落库: %s", event.action)
            return
        row = build_audit_row(event)
        try:
            async with self._session_factory() as detached:
                detached.add(row)
                await detached.commit()
        except Exception:
            logger.exception("审计独立事务写入失败: %s", event.action)

    async def record_denied(self, event: AuditEvent, *, throttle_key: str) -> None:
        if self._redis is not None:
            try:
                first = await self._redis.set(
                    f"audit:deny:{throttle_key}", "1", ex=DENIAL_THROTTLE_SECONDS, nx=True
                )
            except Exception:
                logger.warning("拒绝日志限流不可用，直接写入", exc_info=True)
                first = True
            if not first:
                return
        await self.record_detached(event)


async def record_rejection(audit: AuditSink, event: AuditEvent, *, error_code: str) -> None:
    """安全相关的业务规则拒绝（如 409 SYSTEM_ROLE_IMMUTABLE）：记一条该动作的失败审计。

    event 是被拒绝的那个动作（如 iam.role.update），写入时 outcome 改为 failure 并带上错误码。
    与拒绝访问一样走 record_denied：独立事务写入，请求随后回滚也不丢；同一操作人对同一对象的
    同一动作、同一错误码每分钟一条，反复重试不会刷屏。
    """
    actor = event.actor or audit_actor_var.get()
    actor_id = actor.actor_id if actor is not None else None
    target = f"{event.resource_type}:{event.resource_id}"
    key = f"reject:{actor_id}:{event.action}:{target}:{error_code}"
    failed = replace(event, outcome=AuditOutcome.FAILURE, error_code=error_code)
    await audit.record_denied(failed, throttle_key=key)


async def record_audit(
    session: AsyncSession,
    *,
    actor_id: str,
    action: str,
    resource_type: str,
    resource_id: str,
    summary: dict[str, Any] | None = None,
    ip: str | None = None,
    request_id: str | None = None,
) -> AuditLogTable:
    """在当前数据库事务内追加一条成功的审计记录（兼容旧调用方，类别取 action 的首段）。"""
    ctx = audit_actor_var.get()
    same_actor = ctx is not None and ctx.actor_id == actor_id
    actor = AuditActor(
        actor_id=actor_id,
        actor_type=ActorType.USER,
        actor_name=ctx.actor_name if ctx is not None and same_actor else None,
        ip=ip or (ctx.ip if ctx is not None else None),
        user_agent=ctx.user_agent if ctx is not None else None,
    )
    event = AuditEvent(
        action=action,
        category=action.split(".", 1)[0],
        resource_type=resource_type,
        resource_id=resource_id,
        summary=summary or {},
        actor=actor,
    )
    entry = build_audit_row(event, request_id=request_id)
    session.add(entry)
    return entry
