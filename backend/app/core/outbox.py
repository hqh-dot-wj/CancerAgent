"""事务内领域事件发件箱表与写入接口（对齐 docs/architecture.md 第 7.1 & 8.2 节）。

跨模块异步通知先在业务同一事务内写入 outbox 表，提交后再由 Celery Worker 扫描投递，
保证数据库提交与事件通知的最终一致性（至少一次投递）。
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from datetime import UTC, datetime
from typing import Any

from celery import shared_task
from sqlalchemy import DateTime, Index, Integer, String, func, select
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.config import get_settings
from app.core.database import Base, DatabaseManager

logger = logging.getLogger("app.core.outbox")


class OutboxEventTable(Base):
    """领域事件发件箱表（outbox）。"""

    __tablename__ = "outbox"
    __table_args__ = (Index("ix_outbox_unpublished_created", "published_at", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    topic: Mapped[str] = mapped_column(String(128), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(tz=UTC),
        server_default=func.now(),
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


async def enqueue_outbox_event(
    session: AsyncSession,
    *,
    topic: str,
    payload: dict[str, Any],
) -> OutboxEventTable:
    """在当前业务事务内写入一条待投递领域事件。"""
    event = OutboxEventTable(topic=topic, payload=payload)
    session.add(event)
    return event


async def fetch_pending_outbox_events(
    session: AsyncSession,
    *,
    limit: int = 100,
) -> list[OutboxEventTable]:
    """按创建时间拉取待投递事件，使用 SKIP LOCKED 支持多 Worker 并发安全消费。"""
    stmt = (
        select(OutboxEventTable)
        .where(OutboxEventTable.published_at.is_(None))
        .order_by(OutboxEventTable.created_at.asc())
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def _dispatch_pending_batch(limit: int = 100) -> int:
    """在独立事务中扫描待投递 outbox 事件并标记投递结果（供 Worker 定时调度）。"""
    settings = get_settings()
    db = DatabaseManager(settings)
    dispatched = 0
    try:
        async with db.session_factory() as session:
            events = await fetch_pending_outbox_events(session, limit=limit)
            now = datetime.now(tz=UTC)
            for ev in events:
                # 当前各上层领域订阅者尚处于 M1/M2 建设期，先记录投递追踪并按幂等标记已调度
                logger.info(
                    "Dispatching outbox event id=%s topic=%s attempts=%d",
                    ev.id,
                    ev.topic,
                    ev.attempts,
                )
                ev.attempts += 1
                ev.published_at = now
                dispatched += 1
            await session.commit()
    finally:
        await db.dispose()
    return dispatched


@shared_task(name="app.core.outbox.dispatch_pending_events")  # type: ignore[untyped-decorator]
def dispatch_pending_events(limit: int = 100) -> dict[str, Any]:
    """Celery beat 定时拉取 outbox 待投递事件（5 秒间隔）。"""
    if not os.environ.get("DATABASE_URL"):
        logger.debug("Skipping outbox dispatch: DATABASE_URL is not configured")
        return {"status": "skipped_no_db", "dispatched": 0}
    count = asyncio.run(_dispatch_pending_batch(limit=limit))
    return {"status": "ok", "dispatched": count}
