"""审计（docs/design/store-v1.md 4.10）。

- 成功的写操作用 record，和业务在同一个事务里；
- 被拒绝、失败的用 record_detached：独立事务写入，请求回滚了也不丢；业务规则拒绝的写操作用
  audit_denial 包住；
- 后台任务的操作人是 SYSTEM_ACTOR；
- summary 里不放密码、令牌和 TOTP 密钥。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from app.columns import EMAIL_MAX_LENGTH, PACKAGE_ID_MAX_LENGTH, VERSION_MAX_LENGTH, one_of
from app.database import StoreBase
from app.enums import AuditOutcome
from app.errors import StoreError
from app.ids import ID_MAX_LENGTH, utcnow
from app.middleware import request_id_var

# 目标最长的是「包 ID@版本」
TARGET_ID_MAX_LENGTH = PACKAGE_ID_MAX_LENGTH + 1 + VERSION_MAX_LENGTH
CODE_MAX_LENGTH = 64
IP_MAX_LENGTH = 64


class StoreAuditEventTable(StoreBase):
    __tablename__ = "store_audit_event"
    __table_args__ = (
        CheckConstraint(one_of("outcome", AuditOutcome), name="outcome"),
        Index("ix_store_audit_event_at", "at"),
        Index("ix_store_audit_event_target", "target_type", "target_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    # 没登录成功时没有账号，只有填的邮箱
    actor_id: Mapped[str | None] = mapped_column(String(ID_MAX_LENGTH), nullable=True)
    actor_email: Mapped[str | None] = mapped_column(String(EMAIL_MAX_LENGTH), nullable=True)
    action: Mapped[str] = mapped_column(String(CODE_MAX_LENGTH), nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(TARGET_ID_MAX_LENGTH), nullable=True)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(CODE_MAX_LENGTH), nullable=True)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    ip: Mapped[str | None] = mapped_column(String(IP_MAX_LENGTH), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(ID_MAX_LENGTH), nullable=True)


@dataclass(frozen=True, slots=True)
class Actor:
    """操作人。"""

    account_id: str | None
    email: str | None = None
    ip: str | None = None


SYSTEM_ACTOR = Actor(account_id="system")


@dataclass(frozen=True, slots=True)
class AuditEvent:
    """action 如 publisher.create、version.revoke；target 是 (类型, ID)。"""

    action: str
    actor: Actor
    target: tuple[str, str | None]
    summary: Mapping[str, Any] = field(default_factory=dict)


def _row(event: AuditEvent, outcome: AuditOutcome, error_code: str | None) -> StoreAuditEventTable:
    target_type, target_id = event.target
    return StoreAuditEventTable(
        actor_id=event.actor.account_id,
        actor_email=event.actor.email,
        action=event.action,
        target_type=target_type,
        target_id=target_id,
        outcome=outcome.value,
        error_code=error_code,
        summary=dict(event.summary),
        ip=event.actor.ip,
        request_id=request_id_var.get() or None,
    )


def record(session: AsyncSession, event: AuditEvent) -> None:
    """成功的写操作：和业务写在同一个事务里。"""
    session.add(_row(event, AuditOutcome.SUCCESS, None))


async def record_detached(
    factory: async_sessionmaker[AsyncSession],
    event: AuditEvent,
    *,
    outcome: AuditOutcome,
    error_code: str | None = None,
) -> None:
    """被拒绝、失败的操作：另开事务写入。"""
    async with factory() as session, session.begin():
        session.add(_row(event, outcome, error_code))


@asynccontextmanager
async def audit_denial(
    session: AsyncSession, factory: async_sessionmaker[AsyncSession], event: AuditEvent
) -> AsyncIterator[None]:
    """里面抛 StoreError 就是业务规则拒绝了：记一条 denied，再把错误照常抛出去。

    先回滚请求的事务，放开行锁、还掉连接：一个请求占着两个连接的话，并发的拒绝会把连接池耗光。
    """
    try:
        yield
    except StoreError as error:
        await session.rollback()
        await record_detached(factory, event, outcome=AuditOutcome.DENIED, error_code=error.code)
        raise
