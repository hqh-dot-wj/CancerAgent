"""投递后台任务（docs/design/store-v1.md 4.1）。和业务写在同一个事务里：事务回滚，任务也没有。

同一种任务、同一个 dedup_key 只留一个还在排队的；再投递时把优先级和时间提前到更早的那个，重试次数
从头数。正在跑的不算：它可能已经读完了数据库，后来的变动要再排一个。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import JobKind, JobStatus
from app.ids import utcnow
from app.jobs.tables import JobTable

PRIORITY_URGENT = 0  # 吊销（4.8）
PRIORITY_NORMAL = 100
PRIORITY_BACKGROUND = 200  # 定时重签


async def enqueue(
    session: AsyncSession,
    kind: JobKind,
    payload: Mapping[str, Any] | None = None,
    *,
    dedup_key: str = "",
    priority: int = PRIORITY_NORMAL,
    run_at: datetime | None = None,
    renew: bool = True,
) -> None:
    """renew 为假：只是催一下，没有新的变动，已经排着的那个接着原来的次数往下试。"""
    now = utcnow()
    stmt = insert(JobTable).values(
        kind=kind.value,
        payload=dict(payload or {}),
        dedup_key=dedup_key,
        priority=priority,
        status=JobStatus.QUEUED.value,
        run_at=run_at or now,
        created_at=now,
        updated_at=now,
    )
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=[JobTable.kind, JobTable.dedup_key],
            index_where=text("status = 'queued'"),
            set_={
                "priority": func.least(JobTable.priority, stmt.excluded.priority),
                "run_at": func.least(JobTable.run_at, stmt.excluded.run_at),
                "retry_from": JobTable.attempts if renew else JobTable.retry_from,
                "updated_at": now,
            },
        )
    )


async def enqueue_check(session: AsyncSession, version_id: str) -> None:
    """上传后、重新检查时投递。"""
    await enqueue(session, JobKind.CHECK_VERSION, {"version_id": version_id}, dedup_key=version_id)


async def enqueue_publish(
    session: AsyncSession, *, urgent: bool = False, renew: bool = True
) -> None:
    """有版本要上架、撤回、恢复或吊销时投递；吊销用 urgent。renew 见 enqueue。"""
    priority = PRIORITY_URGENT if urgent else PRIORITY_NORMAL
    await enqueue(session, JobKind.PUBLISH_CHANGES, priority=priority, renew=renew)


async def enqueue_verify_namespace(session: AsyncSession, namespace: str) -> None:
    await enqueue(session, JobKind.VERIFY_NAMESPACE, {"namespace": namespace}, dedup_key=namespace)
