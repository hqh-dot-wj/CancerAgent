"""任务投递的合并和回滚（docs/design/store-v1.md 4.1）。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.enums import JobKind, JobStatus
from app.ids import utcnow
from app.jobs.queue import (
    PRIORITY_NORMAL,
    PRIORITY_URGENT,
    enqueue,
    enqueue_check,
    enqueue_publish,
    enqueue_verify_namespace,
)
from app.jobs.tables import JobTable

pytestmark = pytest.mark.integration
type Factory = async_sessionmaker[AsyncSession]


async def _jobs(db: Factory) -> list[JobTable]:
    async with db() as session:
        return list(await session.scalars(select(JobTable).order_by(JobTable.id)))


async def test_queued_publish_jobs_merge_and_keep_the_higher_priority(db: Factory) -> None:
    async with db() as session, session.begin():
        await enqueue_publish(session)
        await enqueue_publish(session, urgent=True)
        await enqueue_publish(session)
    (job,) = await _jobs(db)
    assert (job.kind, job.priority) == (JobKind.PUBLISH_CHANGES.value, PRIORITY_URGENT)


async def test_merging_a_new_change_renews_the_retries(db: Factory) -> None:
    """排着的已经失败过几次，又并进一个新的变动：重试次数从头数，attempts 还是只增不减。"""
    async with db() as session, session.begin():
        await enqueue_publish(session)
        await session.execute(update(JobTable).values(attempts=5))
        await enqueue_publish(session, renew=False)
    (job,) = await _jobs(db)
    assert (job.attempts, job.retry_from) == (5, 0), "没有新的变动，接着原来的数"

    async with db() as session, session.begin():
        await enqueue_publish(session)
    (job,) = await _jobs(db)
    assert (job.attempts, job.retry_from) == (5, 5)


async def test_running_job_does_not_absorb_later_changes(db: Factory) -> None:
    async with db() as session, session.begin():
        await enqueue_publish(session)
        await session.execute(
            update(JobTable).values(
                status=JobStatus.RUNNING.value, lease_until=utcnow() + timedelta(minutes=1)
            )
        )
        await enqueue_publish(session)
    assert [job.status for job in await _jobs(db)] == ["running", "queued"]


async def test_jobs_for_different_targets_stay_apart(db: Factory) -> None:
    async with db() as session, session.begin():
        await enqueue_check(session, "ver_1")
        await enqueue_check(session, "ver_2")
        await enqueue_check(session, "ver_1")
        await enqueue_verify_namespace(session, "com.example")
    jobs = await _jobs(db)
    assert [job.payload for job in jobs] == [
        {"version_id": "ver_1"},
        {"version_id": "ver_2"},
        {"namespace": "com.example"},
    ]
    assert {job.priority for job in jobs} == {PRIORITY_NORMAL}


async def test_earlier_run_at_wins(db: Factory) -> None:
    now = utcnow()
    async with db() as session, session.begin():
        await enqueue(session, JobKind.RESIGN, run_at=now + timedelta(hours=1))
        await enqueue(session, JobKind.RESIGN, run_at=now)
        await enqueue(session, JobKind.RESIGN, run_at=now + timedelta(hours=2))
    (job,) = await _jobs(db)
    assert job.run_at == now


async def test_rollback_drops_the_job(db: Factory) -> None:
    with pytest.raises(RuntimeError):
        async with db() as session, session.begin():
            await enqueue_publish(session)
            raise RuntimeError("业务失败")
    assert await _jobs(db) == []
