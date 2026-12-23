"""定时投递重签，清掉旧任务和过期的会话，给跑不完的检查一个结局（设计 4.1、4.6、5.4）。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.tables import StoreSessionTable
from app.enums import CheckResult, JobKind, JobStatus, VersionStatus
from app.jobs import scheduler as scheduler_module
from app.jobs.context import JobContext
from app.jobs.queue import PRIORITY_BACKGROUND, PRIORITY_NORMAL, enqueue, enqueue_check
from app.jobs.scheduler import Scheduler
from app.jobs.tables import JobTable
from app.jobs.worker import Worker
from app.packages.tables import CheckReportTable, PackageVersionTable
from tests.support.accounts import add_publisher, add_staff
from tests.support.audits import audit_rows
from tests.support.packages import FUNCTION_ID
from tests.support.versions import add_package, add_version

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]
# 整点；间隔是 60 分钟，所以这一段到 9 点为止
EIGHT = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)


async def _tick(ctx: JobContext, now: datetime) -> None:
    await Scheduler(replace(ctx, clock=lambda: now)).tick()


async def _jobs(db: Factory) -> list[JobTable]:
    async with db() as session:
        return list(await session.scalars(select(JobTable).order_by(JobTable.id)))


async def test_one_resign_per_interval(job_context: JobContext, db: Factory) -> None:
    """几个 worker 同时到点也只投一次；这一段的跑完了也不再投，下一段才有新的。"""
    await asyncio.gather(*(_tick(job_context, EIGHT) for _ in range(4)))
    (job,) = await _jobs(db)
    assert (job.kind, job.priority) == (JobKind.RESIGN.value, PRIORITY_BACKGROUND)

    async with db() as session, session.begin():
        await session.execute(update(JobTable).values(status=JobStatus.DONE.value))
    await _tick(job_context, EIGHT + timedelta(minutes=59, seconds=59))
    assert len(await _jobs(db)) == 1
    await _tick(job_context, EIGHT + timedelta(hours=1))
    assert [job.status for job in await _jobs(db)] == ["done", "queued"]


async def test_manual_resign_does_not_replace_the_scheduled_one(
    job_context: JobContext, db: Factory
) -> None:
    async with db() as session, session.begin():
        await enqueue(session, JobKind.RESIGN)
    await _tick(job_context, EIGHT)
    assert sorted(job.priority for job in await _jobs(db)) == [PRIORITY_NORMAL, PRIORITY_BACKGROUND]


async def test_finished_jobs_are_purged_after_thirty_days(
    job_context: JobContext, db: Factory
) -> None:
    old = EIGHT - timedelta(days=30, seconds=1)
    recent = EIGHT - timedelta(days=30)
    ages = {"old": old, "recent": recent}
    async with db() as session, session.begin():
        session.add_all(
            JobTable(
                kind=JobKind.CHECK_VERSION.value,
                payload={"name": f"{age}-{status}"},
                dedup_key=age,
                priority=PRIORITY_NORMAL,
                status=status,
                lease_until=EIGHT if status is JobStatus.RUNNING else None,
                updated_at=updated_at,
            )
            for age, updated_at in ages.items()
            for status in JobStatus
        )
    await _tick(job_context, EIGHT)
    kept = {
        job.payload["name"] for job in await _jobs(db) if job.kind == JobKind.CHECK_VERSION.value
    }
    assert kept == {"old-queued", "old-running"} | {f"recent-{status}" for status in JobStatus}


async def test_expired_sessions_are_purged(job_context: JobContext, db: Factory) -> None:
    """到期的、闲置太久的都删；还能用的留着。"""
    idle = timedelta(seconds=job_context.settings.session_idle_seconds)
    alive = (EIGHT + timedelta(seconds=1), EIGHT - idle + timedelta(seconds=1))
    sessions = {
        "alive": alive,
        "expired": (EIGHT, alive[1]),
        "idle": (alive[0], EIGHT - idle),
    }
    async with db() as session, session.begin():
        account = await add_staff(session)
        session.add_all(
            StoreSessionTable(
                id_hash=name, account_id=account.id, expires_at=expires, last_seen_at=seen
            )
            for name, (expires, seen) in sessions.items()
        )
    await _tick(job_context, EIGHT)
    async with db() as session:
        kept = await session.scalars(select(StoreSessionTable.id_hash))
        assert [id_hash.strip() for id_hash in kept] == ["alive"]


async def _add_checks(db: Factory, jobs: dict[str, JobStatus | None]) -> dict[str, str]:
    """每个版本都在检查中，任务处在给定的状态；为空的没有任务。返回版本号 → 版本 ID。"""
    async with db() as session, session.begin():
        package = await add_package(session, await add_publisher(session))
        ids = {}
        for number, status in jobs.items():
            version = await add_version(session, package, number, VersionStatus.CHECKING)
            ids[number] = version.id
            if status is not None:
                session.add(
                    JobTable(
                        kind=JobKind.CHECK_VERSION.value,
                        payload={"version_id": version.id},
                        dedup_key=version.id,
                        priority=PRIORITY_NORMAL,
                        status=status.value,
                        lease_until=EIGHT if status is JobStatus.RUNNING else None,
                    )
                )
    return ids


async def _version_statuses(db: Factory) -> dict[str, str]:
    table = PackageVersionTable
    async with db() as session:
        rows = await session.execute(select(table.version, table.status).order_by(table.id))
        return {version: status for version, status in rows}


async def test_checks_that_never_finished_are_closed(job_context: JobContext, db: Factory) -> None:
    """任务已经结束，版本还停在检查中：记成未通过，留一条说明。排着的、跑着的（租约过期的也算）不动。"""
    ids = await _add_checks(
        db,
        {
            "1.0.0": JobStatus.FAILED,
            "1.1.0": JobStatus.DONE,
            "1.2.0": None,
            "2.0.0": JobStatus.QUEUED,
            "2.1.0": JobStatus.RUNNING,
        },
    )
    async with db() as session, session.begin():  # 上次检查留下的，要换掉
        session.add(
            CheckReportTable(
                version_id=ids["1.0.0"],
                position=0,
                checker="structure",
                checker_version="1",
                result=CheckResult.PASSED.value,
            )
        )
    later = EIGHT + timedelta(minutes=30)
    await asyncio.gather(*(_tick(job_context, later) for _ in range(3)))

    closed = ("1.0.0", "1.1.0", "1.2.0")
    assert await _version_statuses(db) == dict.fromkeys(closed, "rejected") | {
        "2.0.0": "checking",
        "2.1.0": "checking",
    }
    async with db() as session:
        reports = list(
            await session.scalars(select(CheckReportTable).order_by(CheckReportTable.version_id))
        )
    assert [report.version_id for report in reports] == [ids[number] for number in closed]
    assert {(report.checker, report.result) for report in reports} == {("structure", "error")}
    findings = [finding for report in reports for finding in report.findings]
    assert {(item["rule"], item["message"]) for item in findings} == {
        ("check-error", "检查没有跑完，仓库人员可以重新检查")
    }
    events = await audit_rows(db, "version.check")
    assert sorted(event.target_id or "" for event in events) == [
        f"{FUNCTION_ID}@{number}" for number in closed
    ], "几个 worker 同时收尾，每个版本也只记一次"
    assert {(event.actor_id, event.summary["status"]) for event in events} == {
        ("system", "rejected")
    }


async def test_finished_versions_are_left_alone(job_context: JobContext, db: Factory) -> None:
    async with db() as session, session.begin():
        package = await add_package(session, await add_publisher(session))
        for minor, status in enumerate(VersionStatus):
            await add_version(session, package, f"1.{minor}.0", status)
    before = await _version_statuses(db)
    await _tick(job_context, EIGHT)
    assert await _version_statuses(db) == before | {"1.0.0": "rejected"}, "只有检查中的那个"


async def test_check_killed_on_every_attempt_ends_in_rejection(
    job_context: JobContext, db: Factory
) -> None:
    """每次都在半路被杀掉，处理函数一直没有机会写结论：任务记 failed 以后，由定时任务收尾。"""
    ids = await _add_checks(db, {"1.0.0": None})
    async with db() as session, session.begin():
        await enqueue_check(session, ids["1.0.0"])
        await session.execute(
            update(JobTable).values(status="running", attempts=4, lease_until=EIGHT)
        )
    await _tick(job_context, EIGHT)
    assert await _version_statuses(db) == {"1.0.0": "checking"}, "worker 还会重新取走"

    ctx = replace(job_context, clock=lambda: EIGHT)
    assert not await Worker(ctx, [JobKind.CHECK_VERSION]).run_once()
    await _tick(job_context, EIGHT)
    assert await _version_statuses(db) == {"1.0.0": "rejected"}


async def test_scheduler_keeps_going_after_an_error(
    job_context: JobContext, db: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler_module, "CHECK_INTERVAL_SECONDS", 0.01)
    failures = iter([True])
    stop = asyncio.Event()

    def flaky_factory() -> AsyncSession:
        if next(failures, False):
            raise OSError("模拟：连不上")
        stop.set()
        return db()

    async with asyncio.timeout(10):
        await Scheduler(replace(job_context, session_factory=flaky_factory)).run(stop)
    assert len(await _jobs(db)) == 1
