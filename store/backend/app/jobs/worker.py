"""store-worker：从 job 表取任务来跑（docs/design/store-v1.md 4.1）。

- 取任务用 FOR UPDATE SKIP LOCKED，按优先级、时间排；取到就写租约，几个 worker 不会取到同一个；
- 边跑边续租。租约过了期还是 running 的，说明那个进程中途没了，重新取走，算一次尝试；
- 处理函数抛异常：没到上限按指数退避重排，到上限记 failed。发布任务的上限更高：密钥服务或者对象存储
  断一阵子，等着上线的吊销也要一直试到下一次定时重签接手；
- 排着的任务并进了新的变动，重试的次数和间隔都从头算（retry_from）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Collection, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.columns import NOTE_MAX_LENGTH
from app.config import StoreSettings
from app.enums import JobKind, JobStatus
from app.jobs.context import JobContext, JobHandler, JobRun
from app.jobs.registry import HANDLERS
from app.jobs.tables import JobTable

logger = logging.getLogger(__name__)

RETRY_BASE = timedelta(seconds=30)
RETRY_MAX = timedelta(minutes=30)
RENEWALS_PER_LEASE = 3
OUTAGE_PAUSE_SECONDS = 10  # 数据库连不上时，隔这么久再试
LEASE_EXPIRED = "上一次运行中断了：进程退出，或者太久没有续租"
MASKED_MIN_LENGTH = 8  # 开发环境的口令短，是 store 这样的常用词，抹了反而看不懂


@dataclass(frozen=True, slots=True)
class Claim:
    """取到的任务。

    attempt 是总的第几次，也是凭据：被别人重新取走以后 attempts 变了，自己的结果就写不进去。
    tries 是这一轮的第几次，退避和上限按它算。
    """

    id: int
    kind: JobKind
    payload: Mapping[str, Any]
    dedup_key: str
    priority: int
    attempt: int
    tries: int


def retry_delay(tries: int) -> timedelta:
    """第 tries 次失败以后等多久：30 秒起，每次翻倍，最多半小时。"""
    return min(RETRY_BASE * 2 ** (tries - 1), RETRY_MAX)


def max_attempts(settings: StoreSettings, kind: JobKind) -> int:
    if kind is JobKind.PUBLISH_CHANGES:
        return settings.publish_max_attempts
    return settings.job_max_attempts


def _known_secrets(settings: StoreSettings) -> list[str]:
    secrets = [
        settings.session_secret_key.get_secret_value(),
        settings.s3_secret_key.get_secret_value(),
        settings.tuf_hsm_pin.get_secret_value(),
        make_url(settings.database_url).password or "",
    ]
    return [secret for secret in secrets if len(secret) >= MASKED_MIN_LENGTH]


def describe_failure(error: Exception, settings: StoreSettings) -> str:
    """异常的类型和说明的第一行，给管理员看。

    SQLAlchemy 的说明里带着 SQL 和参数，只取数据库驱动给的那一句。说明里万一有设置里的密钥，抹掉。
    """
    cause = error.orig if isinstance(error, DBAPIError) and error.orig is not None else error
    lines = str(cause).strip().splitlines()
    text = f"{type(cause).__name__}：{lines[0]}" if lines else type(cause).__name__
    for secret in _known_secrets(settings):
        text = text.replace(secret, "***")
    return text[:NOTE_MAX_LENGTH]


async def claim_job(
    session: AsyncSession, settings: StoreSettings, now: datetime, kinds: Collection[JobKind]
) -> Claim | None:
    """取一个到期的任务，写上租约。

    进程在最后一次尝试里没了，处理函数就没机会给业务一个结局（如检查出错算驳回），所以多给一次；
    再没了才记成 failed。
    """
    in_scope = JobTable.kind.in_([kind.value for kind in kinds])
    abandoned = and_(JobTable.status == JobStatus.RUNNING.value, JobTable.lease_until <= now)
    tries = JobTable.attempts - JobTable.retry_from
    exhausted = or_(
        *(and_(JobTable.kind == kind.value, tries > max_attempts(settings, kind)) for kind in kinds)
    )
    await session.execute(
        update(JobTable)
        .where(abandoned, exhausted)
        .values(status=JobStatus.FAILED.value, lease_until=None, last_error=LEASE_EXPIRED)
    )
    queued = and_(JobTable.status == JobStatus.QUEUED.value, JobTable.run_at <= now)
    job = await session.scalar(
        select(JobTable)
        .where(in_scope, or_(queued, abandoned))
        .order_by(JobTable.priority, JobTable.run_at, JobTable.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is None:
        return None
    if job.status == JobStatus.RUNNING.value:
        logger.warning("任务 %s（%s）的租约过期了，重新取走", job.id, job.kind)
        job.last_error = LEASE_EXPIRED
    job.status = JobStatus.RUNNING.value
    job.attempts += 1
    job.lease_until = now + timedelta(seconds=settings.job_lease_seconds)
    return Claim(
        id=job.id,
        kind=JobKind(job.kind),
        payload=job.payload,
        dedup_key=job.dedup_key,
        priority=job.priority,
        attempt=job.attempts,
        tries=job.attempts - job.retry_from,
    )


def _owned(claim: Claim) -> ColumnElement[bool]:
    """还在自己手里。"""
    return and_(
        JobTable.id == claim.id,
        JobTable.status == JobStatus.RUNNING.value,
        JobTable.attempts == claim.attempt,
    )


async def _write(session: AsyncSession, claim: Claim, **values: Any) -> bool:
    """改自己手里的任务；已经不在自己手里时不改，返回假。"""
    stmt = update(JobTable).where(_owned(claim)).values(**values).returning(JobTable.id)
    return await session.scalar(stmt) is not None


async def _reschedule(session: AsyncSession, claim: Claim, *, run_at: datetime, error: str) -> bool:
    """排回去重试。运行期间同一件事又排了一个时，交给那一个：自己记成 failed，优先级让给它。"""
    try:
        async with session.begin_nested():
            return await _write(
                session,
                claim,
                status=JobStatus.QUEUED.value,
                run_at=run_at,
                lease_until=None,
                last_error=error,
            )
    except IntegrityError:  # uq_job_queued_dedup：同类、同键的任务只能有一个在排队
        await session.execute(
            update(JobTable)
            .where(
                JobTable.kind == claim.kind.value,
                JobTable.dedup_key == claim.dedup_key,
                JobTable.status == JobStatus.QUEUED.value,
            )
            .values(priority=func.least(JobTable.priority, claim.priority))
        )
        return await _give_up(session, claim, error)


async def _give_up(session: AsyncSession, claim: Claim, error: str) -> bool:
    return await _write(
        session, claim, status=JobStatus.FAILED.value, lease_until=None, last_error=error
    )


async def pause(stop: asyncio.Event, seconds: float) -> None:
    """等一会儿；要停的话马上返回。"""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)


class Worker:
    """一次跑一个任务。kinds 限定它管哪几类。"""

    def __init__(
        self,
        ctx: JobContext,
        kinds: Collection[JobKind] = tuple(JobKind),
        handlers: Mapping[JobKind, JobHandler] = HANDLERS,
    ) -> None:
        self._ctx = ctx
        self._kinds = kinds
        self._handlers = handlers

    async def run(self, stop: asyncio.Event) -> None:
        """跑到 stop 为止；手上的任务跑完才返回。"""
        while not stop.is_set():
            wait_seconds = self._ctx.settings.worker_poll_seconds
            try:
                if await self.run_once():
                    continue
            except Exception:
                logger.exception("取任务或者写结果失败，过一会儿再试")
                wait_seconds = OUTAGE_PAUSE_SECONDS
            await pause(stop, wait_seconds)

    async def run_once(self) -> bool:
        """取一个到期的任务跑完；没有时返回假。"""
        ctx = self._ctx
        async with ctx.session_factory() as session, session.begin():
            claim = await claim_job(session, ctx.settings, ctx.clock(), self._kinds)
        if claim is None:
            return False
        await self._run(claim)
        return True

    async def _run(self, claim: Claim) -> None:
        is_last = claim.tries >= max_attempts(self._ctx.settings, claim.kind)
        run = JobRun(payload=claim.payload, attempt=claim.tries, is_last=is_last)
        logger.info("任务 %s（%s）开始，第 %d 次", claim.id, claim.kind, claim.tries)
        try:
            async with self._renewing(claim):
                await self._handlers[claim.kind](self._ctx, run)
        except Exception as error:
            logger.warning("任务 %s（%s）失败", claim.id, claim.kind, exc_info=error)
            written = await self._record_failure(claim, run, error)
        else:
            logger.info("任务 %s（%s）完成", claim.id, claim.kind)
            written = await self._record_success(claim)
        if not written:
            logger.warning("任务 %s（%s）已经被别的 worker 取走，结果作废", claim.id, claim.kind)

    async def _record_success(self, claim: Claim) -> bool:
        async with self._ctx.session_factory() as session, session.begin():
            return await _write(
                session, claim, status=JobStatus.DONE.value, lease_until=None, last_error=None
            )

    async def _record_failure(self, claim: Claim, run: JobRun, error: Exception) -> bool:
        reason = describe_failure(error, self._ctx.settings)
        async with self._ctx.session_factory() as session, session.begin():
            if run.is_last:
                return await _give_up(session, claim, reason)
            run_at = self._ctx.clock() + retry_delay(run.attempt)
            return await _reschedule(session, claim, run_at=run_at, error=reason)

    @asynccontextmanager
    async def _renewing(self, claim: Claim) -> AsyncIterator[None]:
        """检查一个包可能比租约还久，跑着的时候一直续。"""
        finished = asyncio.Event()
        renewal = asyncio.create_task(self._renew_until(claim, finished))
        try:
            yield
        finally:
            finished.set()
            await renewal

    async def _renew_until(self, claim: Claim, finished: asyncio.Event) -> None:
        lease = self._ctx.settings.job_lease_seconds
        await pause(finished, lease / RENEWALS_PER_LEASE)
        while not finished.is_set():
            try:
                async with self._ctx.session_factory() as session, session.begin():
                    until = self._ctx.clock() + timedelta(seconds=lease)
                    await _write(session, claim, lease_until=until)
            except Exception:
                logger.warning("任务 %s 续租失败，下次再试", claim.id, exc_info=True)
            await pause(finished, lease / RENEWALS_PER_LEASE)
