"""取任务、重试、租约（docs/design/store-v1.md 4.1）。处理函数都是测试里给的。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.enums import JobKind, JobStatus
from app.ids import utcnow
from app.jobs import worker as worker_module
from app.jobs.context import JobContext, JobRun
from app.jobs.queue import (
    PRIORITY_BACKGROUND,
    PRIORITY_NORMAL,
    PRIORITY_URGENT,
    enqueue,
    enqueue_publish,
)
from app.jobs.tables import JobTable
from app.jobs.worker import LEASE_EXPIRED, Worker, claim_job, describe_failure, retry_delay
from tests.conftest import make_settings

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]
TICK = timedelta(seconds=1)


@dataclass
class Recorder:
    """记下跑过的任务；error 不为空时抛它；during 在处理函数里面跑。"""

    runs: list[JobRun] = field(default_factory=list)
    error: Exception | None = None
    during: Callable[[JobRun], Any] | None = None

    async def __call__(self, _ctx: JobContext, run: JobRun) -> None:
        self.runs.append(run)
        if self.during is not None:
            await self.during(run)
        if self.error is not None:
            raise self.error

    @property
    def names(self) -> list[object]:
        return [run.payload.get("name") for run in self.runs]


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


def _worker(ctx: JobContext, recorder: Recorder, *, now: datetime | None = None) -> Worker:
    if now is not None:
        ctx = replace(ctx, clock=lambda: now)
    return Worker(ctx, handlers=dict.fromkeys(JobKind, recorder))


def _with_settings(ctx: JobContext, **changes: object) -> JobContext:
    """直接换掉设置里的值，不受取值范围限制：租约最短 30 秒，测试等不起。"""
    return replace(ctx, settings=ctx.settings.model_copy(update=changes))


async def _add(db: Factory, name: str, **options: Any) -> None:
    async with db() as session, session.begin():
        await enqueue(session, JobKind.CHECK_VERSION, {"name": name}, dedup_key=name, **options)


async def _jobs(db: Factory) -> list[JobTable]:
    async with db() as session:
        return list(await session.scalars(select(JobTable).order_by(JobTable.id)))


async def _job(db: Factory) -> JobTable:
    (job,) = await _jobs(db)
    return job


async def _run_all(worker: Worker) -> None:
    while await worker.run_once():
        pass


async def _fail_until_the_limit(ctx: JobContext, db: Factory, recorder: Recorder) -> JobTable:
    """每次都失败，一到时间就重试，直到不再排。"""
    recorder.error = ValueError("密钥服务连不上")
    while (job := await _job(db)).status == "queued":
        assert await _worker(ctx, recorder, now=job.run_at).run_once()
    return job


async def test_urgent_jobs_go_first_then_older_ones(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    now = utcnow()
    await _add(db, "background", priority=PRIORITY_BACKGROUND, run_at=now - 9 * TICK)
    await _add(db, "normal-late", priority=PRIORITY_NORMAL, run_at=now - TICK)
    await _add(db, "normal-early", priority=PRIORITY_NORMAL, run_at=now - 2 * TICK)
    await _add(db, "urgent", priority=PRIORITY_URGENT, run_at=now)
    await _add(db, "not-due", priority=PRIORITY_URGENT, run_at=now + TICK)
    await _run_all(_worker(job_context, recorder, now=now))
    assert recorder.names == ["urgent", "normal-early", "normal-late", "background"]
    statuses = {job.payload["name"]: job.status for job in await _jobs(db)}
    assert statuses.pop("not-due") == "queued"
    assert set(statuses.values()) == {"done"}


async def test_only_its_own_kinds_are_taken(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    """吊销和检查分两路跑：一路忙着，另一路的任务照样有人取。"""
    await _add(db, "check")
    async with db() as session, session.begin():
        await enqueue_publish(session)
    handlers = dict.fromkeys(JobKind, recorder)
    signing = Worker(job_context, [JobKind.PUBLISH_CHANGES, JobKind.RESIGN], handlers)
    await _run_all(signing)
    assert [job.status for job in await _jobs(db)] == ["queued", "done"]


async def test_failures_back_off_until_the_limit(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    now = utcnow()
    await _add(db, "job", run_at=now)
    recorder.error = ValueError("第一行\n第二行")
    expected = [("queued", 30), ("queued", 60), ("failed", None)]
    for attempt, (status, delay) in enumerate(expected, start=1):
        assert await _worker(job_context, recorder, now=now).run_once()
        job = await _job(db)
        assert (job.status, job.attempts, job.lease_until) == (status, attempt, None)
        assert job.last_error == "ValueError：第一行"
        if delay is not None:
            due = now + timedelta(seconds=delay)
            assert job.run_at == due
            early = _worker(job_context, recorder, now=due - timedelta(milliseconds=1))
            assert not await early.run_once(), "没到时间不取"
            now = due
    assert not await _worker(job_context, recorder, now=now + timedelta(days=1)).run_once()
    assert [(run.attempt, run.is_last) for run in recorder.runs] == [
        (1, False),
        (2, False),
        (3, True),
    ]


async def test_publishing_keeps_trying_until_the_next_resign_takes_over(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    """等着上线的可能是吊销：中间断开的时间不超过两次定时重签的间隔。"""
    started = utcnow()
    async with db() as session, session.begin():
        await enqueue_publish(session)
        await session.execute(update(JobTable).values(run_at=started))
    job = await _fail_until_the_limit(job_context, db, recorder)
    assert (job.status, job.attempts) == ("failed", 8)
    assert [run.is_last for run in recorder.runs] == [False] * 7 + [True]
    assert job.run_at - started >= timedelta(minutes=job_context.settings.tuf_resign_minutes)


async def test_change_merged_into_a_failing_job_gets_every_retry(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    """排着的发布已经失败了 7 次，这时吊销一个版本：不能只剩最后一次机会，间隔也从 30 秒起。"""
    async with db() as session, session.begin():
        await enqueue_publish(session)
        late = utcnow() + timedelta(minutes=30)
        await session.execute(update(JobTable).values(attempts=7, run_at=late))
        await enqueue_publish(session, urgent=True)
    merged = await _job(db)
    assert merged.run_at < late, "不用等到原来的下一次"

    recorder.error = ValueError("密钥服务连不上")
    assert await _worker(job_context, recorder, now=merged.run_at).run_once()
    assert (await _job(db)).run_at == merged.run_at + timedelta(seconds=30)
    job = await _fail_until_the_limit(job_context, db, recorder)
    assert (job.status, job.attempts) == ("failed", 15)
    assert [run.attempt for run in recorder.runs] == list(range(1, 9))
    assert [run.is_last for run in recorder.runs] == [False] * 7 + [True]


def test_backoff_doubles_up_to_half_an_hour() -> None:
    minutes = [retry_delay(attempt).total_seconds() / 60 for attempt in range(1, 10)]
    assert minutes == [0.5, 1, 2, 4, 8, 16, 30, 30, 30]


async def test_success_clears_the_last_error(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    now = utcnow()
    await _add(db, "job", run_at=now)
    recorder.error = ValueError("说明")
    await _worker(job_context, recorder, now=now).run_once()
    recorder.error = None
    await _worker(job_context, recorder, now=now + timedelta(minutes=1)).run_once()
    job = await _job(db)
    assert (job.status, job.attempts, job.last_error, job.lease_until) == ("done", 2, None, None)


@pytest.mark.security
def test_last_error_has_no_secrets() -> None:
    settings = make_settings(
        database_url="postgresql+psycopg://store:test-secret-value-02@db.test/store",
        s3_secret_key="test-secret-value-03",
        tuf_hsm_pin="test-secret-value-04",
    )
    secrets = [settings.session_secret_key.get_secret_value()]
    secrets += [f"test-secret-value-0{number}" for number in (2, 3, 4)]
    described = describe_failure(RuntimeError(f"连不上：{'、'.join(secrets)}"), settings)
    assert described == "RuntimeError：连不上：***、***、***、***"


def test_last_error_is_short() -> None:
    settings = make_settings()
    assert describe_failure(TimeoutError(), settings) == "TimeoutError"
    long = describe_failure(RuntimeError("很" * 1000), settings)
    assert (len(long), long[:16]) == (500, "RuntimeError：很很很")


async def test_last_error_has_no_sql(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    """SQLAlchemy 的说明里有语句和参数，只留数据库自己的那一句。"""
    await _add(db, "job")

    async def bad_query(_run: JobRun) -> None:
        async with db() as session:
            await session.execute(
                text("SELECT CAST(:value AS integer)"), {"value": "test-secret-value-05"}
            )

    recorder.during = bad_query
    await _worker(job_context, recorder).run_once()
    error = (await _job(db)).last_error
    assert error is not None
    assert "SELECT" not in error
    assert error.startswith("InvalidTextRepresentation：")


async def _abandon(
    db: Factory, *, attempts: int, lease_until: datetime, retry_from: int = 0
) -> None:
    """做成被杀掉的进程留下的样子。"""
    async with db() as session, session.begin():
        await session.execute(
            update(JobTable).values(
                status=JobStatus.RUNNING.value,
                attempts=attempts,
                retry_from=retry_from,
                lease_until=lease_until,
            )
        )


async def test_expired_lease_is_taken_over(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    now = utcnow()
    await _add(db, "job", run_at=now)
    await _abandon(db, attempts=1, lease_until=now)
    assert not await _worker(job_context, recorder, now=now - TICK).run_once(), "租约没过期"
    recorder.error = ValueError("还是失败")
    assert await _worker(job_context, recorder, now=now).run_once()
    job = await _job(db)
    assert [run.attempt for run in recorder.runs] == [2], "被中断的那次也算一次"
    assert (job.status, job.attempts, job.last_error) == ("queued", 2, "ValueError：还是失败")


async def test_killed_on_the_last_attempt_gets_one_closing_run(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    """最后一次里进程没了：再给一次收尾，处理函数才有机会写结局；又没了就记 failed，不再跑。"""
    now = utcnow()
    await _add(db, "job", run_at=now)
    await _abandon(db, attempts=3, lease_until=now)
    await _worker(job_context, recorder, now=now).run_once()
    assert [(run.attempt, run.is_last) for run in recorder.runs] == [(4, True)]
    assert (await _job(db)).status == "done"

    recorder.runs.clear()
    await _abandon(db, attempts=4, lease_until=now)
    assert not await _worker(job_context, recorder, now=now).run_once()
    job = await _job(db)
    assert (job.status, job.lease_until, job.last_error) == ("failed", None, LEASE_EXPIRED)
    assert recorder.runs == []


async def test_killed_job_counts_from_the_last_merge(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    """总次数早就过了上限，这一轮才第 2 次：接着重试，不能直接记 failed。"""
    now = utcnow()
    await _add(db, "job", run_at=now)
    await _abandon(db, attempts=11, retry_from=10, lease_until=now)
    await _worker(job_context, recorder, now=now).run_once()
    assert [(run.attempt, run.is_last) for run in recorder.runs] == [(2, False)]
    assert (await _job(db)).attempts == 12


async def test_long_job_keeps_renewing_its_lease(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    """任务比租约还长：一直续着，别的 worker 取不走。"""
    await _add(db, "job")
    ctx = _with_settings(job_context, job_lease_seconds=0.3)
    other = Recorder()

    async def outlive_the_lease(_run: JobRun) -> None:
        started = (await _job(db)).lease_until
        async with asyncio.timeout(10):
            while utcnow() < started + timedelta(seconds=0.3):
                assert not await _worker(ctx, other).run_once()
                await asyncio.sleep(0.02)

    recorder.during = outlive_the_lease
    await _worker(ctx, recorder).run_once()
    job = await _job(db)
    assert (job.status, job.attempts, other.runs) == ("done", 1, [])


@pytest.mark.parametrize("error", [None, ValueError("失败")], ids=["success", "failure"])
async def test_result_is_dropped_after_losing_the_job(
    job_context: JobContext, db: Factory, recorder: Recorder, error: Exception | None
) -> None:
    """卡住太久被别的 worker 取走了：回来以后不能改那边正在跑的。"""
    now = utcnow()
    await _add(db, "job", run_at=now)
    later = now + timedelta(hours=1)

    async def taken_over(_run: JobRun) -> None:
        async with db() as session, session.begin():
            assert await claim_job(session, job_context.settings, later, JobKind) is not None

    recorder.during = taken_over
    recorder.error = error
    await _worker(job_context, recorder, now=now).run_once()
    job = await _job(db)
    assert (job.status, job.attempts, job.last_error) == ("running", 2, LEASE_EXPIRED)
    assert job.lease_until == later + timedelta(seconds=job_context.settings.job_lease_seconds)


async def test_retry_merges_into_a_job_queued_meanwhile(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    """跑着的时候又排了一个同样的：失败以后不再排第二个，把自己的优先级让给它。"""
    async with db() as session, session.begin():
        await enqueue_publish(session, urgent=True)

    async def enqueue_again(_run: JobRun) -> None:
        async with db() as session, session.begin():
            await enqueue_publish(session)

    recorder.during = enqueue_again
    recorder.error = ValueError("失败")
    await _worker(job_context, recorder).run_once()
    first, second = await _jobs(db)
    assert (first.status, first.last_error) == ("failed", "ValueError：失败")
    assert (second.status, second.priority, second.attempts) == ("queued", PRIORITY_URGENT, 0)


async def test_two_workers_never_take_the_same_job(job_context: JobContext, db: Factory) -> None:
    """第一个还没提交时，第二个不等它，直接取下一个。"""
    now = utcnow()
    for name in ("first", "second"):
        await _add(db, name, run_at=now)
    settings = job_context.settings
    async with asyncio.timeout(10), db() as one, db() as two, db() as three:
        claims = [await claim_job(session, settings, now, JobKind) for session in (one, two, three)]
    names = [claim.payload["name"] if claim is not None else None for claim in claims]
    assert names == ["first", "second", None]


async def test_stop_finishes_the_running_job_only(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    now = utcnow()
    await _add(db, "running", run_at=now - TICK)
    await _add(db, "waiting", run_at=now)
    stop = asyncio.Event()

    async def ask_to_stop(_run: JobRun) -> None:
        stop.set()
        await asyncio.sleep(0.05)

    recorder.during = ask_to_stop
    async with asyncio.timeout(10):
        await _worker(job_context, recorder).run(stop)
    assert [job.status for job in await _jobs(db)] == ["done", "queued"]


async def test_idle_worker_picks_up_new_jobs_and_stops_at_once(
    job_context: JobContext, db: Factory, recorder: Recorder
) -> None:
    stop = asyncio.Event()

    async def done(_run: JobRun) -> None:
        stop.set()

    recorder.during = done
    ctx = _with_settings(job_context, worker_poll_seconds=0.02)
    running = asyncio.create_task(_worker(ctx, recorder).run(stop))
    await _add(db, "job")
    async with asyncio.timeout(10):
        await running
    assert recorder.names == ["job"]

    patient = _with_settings(job_context, worker_poll_seconds=60)
    stop.clear()
    idle = asyncio.create_task(_worker(patient, recorder).run(stop))
    await asyncio.sleep(0.1)
    stop.set()
    async with asyncio.timeout(5):
        await idle


async def test_database_outage_does_not_kill_the_worker(
    job_context: JobContext, db: Factory, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _add(db, "job")
    monkeypatch.setattr(worker_module, "OUTAGE_PAUSE_SECONDS", 0.01)
    failures = iter([True, True])

    def flaky_factory() -> AsyncSession:
        if next(failures, False):
            raise DBAPIError("SELECT 1", {}, OSError("连不上"))
        return db()

    stop = asyncio.Event()

    async def done(_run: JobRun) -> None:
        stop.set()

    recorder.during = done
    ctx = replace(job_context, session_factory=flaky_factory)
    async with asyncio.timeout(10):
        await _worker(ctx, recorder).run(stop)
    assert (await _job(db)).status == "done"
