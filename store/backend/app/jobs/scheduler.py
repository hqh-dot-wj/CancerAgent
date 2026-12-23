"""定时投递重签，顺带清掉旧数据；给没有下文的检查收尾（docs/design/store-v1.md 4.1、4.6、5.4）。

每个 store-worker 都跑这一份。时间按 tuf_resign_minutes 分段，段的编号写进 dedup_key；这一段投过了
（不管跑没跑完）就不再投，几个 worker 合起来一段也只投一次。收尾每次都看一遍（checker/closing.py）。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import BigInteger, delete, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.tables import StoreSessionTable
from app.checker.closing import close_abandoned_checks
from app.config import StoreSettings
from app.enums import JobKind, JobStatus
from app.jobs.context import JobContext
from app.jobs.queue import PRIORITY_BACKGROUND, enqueue
from app.jobs.tables import JobTable
from app.jobs.worker import pause

logger = logging.getLogger(__name__)

SCHEDULE_LOCK_KEY = 0x5343_4845_4455_4C45  # "SCHEDULE"，全库唯一
CHECK_INTERVAL_SECONDS = 60
JOB_RETENTION = timedelta(days=30)
FINISHED = (JobStatus.DONE.value, JobStatus.FAILED.value)


def resign_slot(now: datetime, settings: StoreSettings) -> str:
    interval = timedelta(minutes=settings.tuf_resign_minutes).total_seconds()
    return f"slot:{int(now.timestamp() // interval)}"


async def schedule_resign(session: AsyncSession, settings: StoreSettings, now: datetime) -> bool:
    """这一段还没投过才投，返回投了没有。"""
    await session.execute(
        select(func.pg_advisory_xact_lock(literal(SCHEDULE_LOCK_KEY, BigInteger)))
    )
    slot = resign_slot(now, settings)
    scheduled = await session.scalar(
        select(JobTable.id)
        .where(JobTable.kind == JobKind.RESIGN.value, JobTable.dedup_key == slot)
        .limit(1)
    )
    if scheduled is not None:
        return False
    await enqueue(session, JobKind.RESIGN, dedup_key=slot, priority=PRIORITY_BACKGROUND)
    return True


async def purge_old_rows(session: AsyncSession, settings: StoreSettings, now: datetime) -> None:
    """结束了 30 天的任务，和过期的登录会话。"""
    await session.execute(
        delete(JobTable).where(
            JobTable.status.in_(FINISHED), JobTable.updated_at < now - JOB_RETENTION
        )
    )
    idle_since = now - timedelta(seconds=settings.session_idle_seconds)
    await session.execute(
        delete(StoreSessionTable).where(
            or_(StoreSessionTable.expires_at <= now, StoreSessionTable.last_seen_at <= idle_since)
        )
    )


class Scheduler:
    def __init__(self, ctx: JobContext) -> None:
        self._ctx = ctx

    async def tick(self) -> None:
        ctx = self._ctx
        now = ctx.clock()
        async with ctx.session_factory() as session, session.begin():
            if await schedule_resign(session, ctx.settings, now):
                await purge_old_rows(session, ctx.settings, now)
        # 分开提交：收尾出错，也不耽误重签
        async with ctx.session_factory() as session, session.begin():
            await close_abandoned_checks(session)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.tick()
            except Exception:
                logger.exception("定时投递失败，过一会儿再试")
            await pause(stop, CHECK_INTERVAL_SECONDS)
