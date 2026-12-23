"""runtime 模块的 Celery 任务（docs/design/agent-v1.md 第 11.5、14.7、14.9、14.11 节，
产出文件的清理见 docs/design/store-v1.md 10.5）。

任务名被 worker/celery_app.py 的路由、beat_schedule.py 的定时项按名引用，不要改。
任务函数只是壳：解析参数后交给同名的异步函数，集成测试直接调异步函数。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import RUNTIME_GRAPH_LIMIT_FACTOR, Settings
from app.core.locking import DistributedLockManager
from app.core.redis import RunEventStream
from app.core.storage import ObjectsNotDeletedError
from app.core.utils import gather_bounded, utcnow
from app.core.worker_runtime import CeleryTaskQueue, register_task, worker_resources
from app.runtime import endings, pending, purge_repo, repo
from app.runtime.deps import (
    DISPATCH_FAILED_MESSAGE,
    ENGINE_CRASH_MESSAGE,
    EXECUTE_RUN_TASK,
    EngineEntry,
    RunQueue,
    RuntimeWorkerContext,
    run_engine_guarded,
    run_runtime_task,
)
from app.runtime.engine import EngineDeps
from app.runtime.enums import RunErrorCode
from app.runtime.purge_repo import PurgeableFile
from app.runtime.repo import EndedRun

__all__ = [
    "EXECUTE_SOFT_TIME_LIMIT_SECONDS",
    "EXECUTE_TIME_LIMIT_SECONDS",
    "EXPIRE_BATCH_SIZE",
    "EXPIRE_PENDING_TASK",
    "PURGE_BATCH_SIZE",
    "QUEUED_DEBUG_MAX_SECONDS",
    "RESUME_RUN_TASK",
    "FileObjects",
    "FilePurgeReport",
    "PurgeReport",
    "execute_run",
    "expire_pending_items",
    "expire_pending_once",
    "purge_expired_run_files",
    "purge_expired_runs",
    "purge_run_files",
    "purge_runs",
    "reap_stale_runs",
    "reap_stale_runs_once",
    "resume_guarded",
    "resume_run",
]

logger = logging.getLogger("app.runtime.tasks")

# Settings.runtime_task_timeout_seconds 的上限；图上 limits 最多再放大 RUNTIME_GRAPH_LIMIT_FACTOR 倍
TASK_TIMEOUT_CAP_SECONDS = 3600
# 引擎超时以后收尾（写终态、发事件）留的时间；不传时限就是全局的 300/360 秒，长运行会被杀
RUN_WRAP_UP_SECONDS = 300
EXECUTE_SOFT_TIME_LIMIT_SECONDS = (
    RUNTIME_GRAPH_LIMIT_FACTOR * TASK_TIMEOUT_CAP_SECONDS + RUN_WRAP_UP_SECONDS
)
EXECUTE_TIME_LIMIT_SECONDS = EXECUTE_SOFT_TIME_LIMIT_SECONDS + RUN_WRAP_UP_SECONDS
# 任务型的调试运行排队超过这么久按丢失处理：它占着本人的并发名额，页面上的人也等不了这么久
QUEUED_DEBUG_MAX_SECONDS = 1800
PURGE_BATCH_SIZE = 1000
RESUME_RUN_TASK = "app.runtime.tasks.resume_run"
EXPIRE_PENDING_TASK = "app.runtime.tasks.expire_pending_items"
# 一次巡检最多处理这么多个到期的暂停运行，剩下的下一分钟接着处理；同时处理的个数
EXPIRE_BATCH_SIZE = 100
EXPIRE_CONCURRENCY = 8
# 一次清理最多删这么多批，剩下的下次接着删，免得一次占着 worker 太久
PURGE_MAX_BATCHES = 100

SessionFactory = async_sessionmaker[AsyncSession]
DeleteBatch = Callable[[AsyncSession], Awaitable[int]]
PickFiles = Callable[[AsyncSession], Awaitable[Sequence[PurgeableFile]]]
SettleFiles = Callable[[AsyncSession, Sequence[str]], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class PurgeReport:
    expired: int
    over_limit: int
    orphans: int  # 父运行已经删掉的子运行


@dataclass(frozen=True, slots=True)
class FilePurgeReport:
    expired: int  # 过期、删了对象的
    orphans: int  # 运行已经删掉、连行一起删的


class FileObjects(Protocol):
    """对象存储里清理要用的部分（core/storage.py 的 S3StorageClient）。不存在的对象不算错，
    有没删掉的抛 ObjectsNotDeletedError。"""

    async def delete_objects(self, keys: Sequence[str]) -> None: ...


# ---------------------------------------------------------------- 执行


@register_task(
    EXECUTE_RUN_TASK,
    soft_time_limit=EXECUTE_SOFT_TIME_LIMIT_SECONDS,
    time_limit=EXECUTE_TIME_LIMIT_SECONDS,
)
def execute_run(run_id: str) -> None:
    """任务型运行，在 runtime 队列里跑（第 14.11 节）。

    重复投递不在这里去重：引擎的 start 用带条件的 UPDATE（queued → running）认领运行，
    认领不到（已经在跑、已经结束）就直接返回。
    """
    target = repo.parse_uuid(run_id)
    if target is None:
        logger.warning("execute_run 的参数不是合法的运行 id：%r", run_id)
        return
    run_runtime_task(lambda ctx: run_engine_guarded(ctx.engine, ctx.deps, target))


async def resume_guarded(entry: EngineEntry, deps: EngineDeps, run_id: uuid.UUID) -> None:
    """同 run_engine_guarded，入口换成 resume：引擎没接住的异常兜底标为 failed。"""
    try:
        await entry.resume(run_id, deps)
    except Exception:
        logger.exception("运行 %s 恢复时引擎异常退出", run_id)
        await endings.fail_run(
            deps.session_factory,
            deps.events,
            run_id,
            code=RunErrorCode.INTERNAL_ERROR,
            message=ENGINE_CRASH_MESSAGE,
        )


@register_task(
    RESUME_RUN_TASK,
    soft_time_limit=EXECUTE_SOFT_TIME_LIMIT_SECONDS,
    time_limit=EXECUTE_TIME_LIMIT_SECONDS,
)
def resume_run(run_id: str) -> None:
    """巡检把到期的待处理项处理完以后投递（第 14.7 节）。对话型也在 worker 里接着跑，
    事件照常经 Redis 推给页面。认领不到（已经在跑、已经结束）就直接返回。
    """
    target = repo.parse_uuid(run_id)
    if target is None:
        logger.warning("resume_run 的参数不是合法的运行 id：%r", run_id)
        return
    run_runtime_task(lambda ctx: resume_guarded(ctx.engine, ctx.deps, target))


# ---------------------------------------------------------------- 待处理项到期（第 14.7 节）


async def expire_pending_once(
    deps: EngineDeps, locks: DistributedLockManager, queue: RunQueue
) -> list[uuid.UUID]:
    """到了截止时间的待处理项按超时处理；处理完的运行投递恢复，返回这些运行。

    先取一批到期的（SKIP LOCKED，取完就放开行锁），再逐个加锁处理（pending.expire_run）：
    接口正在处理的、另一个巡检正在处理的跳过。投递失败的运行标为 failed。
    """
    factory = deps.session_factory
    async with factory() as session:
        due = await repo.list_due_paused_runs(session, limit=EXPIRE_BATCH_SIZE)
        await session.commit()

    async def expire(run_id: uuid.UUID) -> bool:
        if not await pending.expire_run(factory, locks, run_id):
            return False
        if await queue.send(RESUME_RUN_TASK, (str(run_id),)):
            return True
        await endings.fail_run(
            factory,
            deps.events,
            run_id,
            code=RunErrorCode.INTERNAL_ERROR,
            message=DISPATCH_FAILED_MESSAGE,
        )
        return False

    resumed = await gather_bounded(due, expire, concurrency=EXPIRE_CONCURRENCY)
    return [run_id for run_id, done in zip(due, resumed, strict=True) if done]


async def _expire(ctx: RuntimeWorkerContext) -> list[uuid.UUID]:
    return await expire_pending_once(ctx.deps, worker_resources().redis.locks, CeleryTaskQueue())


@register_task(EXPIRE_PENDING_TASK)
def expire_pending_items() -> dict[str, int]:
    """每 60 秒一次；返回本次处理完、投递了恢复的运行数。"""
    resumed = run_runtime_task(_expire)
    if resumed:
        logger.info("待处理项到期，%d 个运行按超时处理后恢复", len(resumed))
    return {"resumed": len(resumed)}


# ---------------------------------------------------------------- 巡检（第 14.9 节）


async def reap_stale_runs_once(
    factory: SessionFactory, events: RunEventStream, settings: Settings
) -> list[EndedRun]:
    """按数据库的时钟比较心跳：引擎写心跳用的也是它。"""
    return await endings.interrupt_stale(
        factory,
        events,
        heartbeat_timeout=timedelta(seconds=settings.runtime_heartbeat_timeout_seconds),
        queued_debug_timeout=timedelta(seconds=QUEUED_DEBUG_MAX_SECONDS),
    )


async def _reap(ctx: RuntimeWorkerContext) -> list[EndedRun]:
    deps = ctx.deps
    return await reap_stale_runs_once(deps.session_factory, deps.events, deps.settings)


@register_task("app.runtime.tasks.reap_stale_runs")
def reap_stale_runs() -> dict[str, int]:
    """心跳超时的运行标为中断，每 60 秒一次；返回本次中断的条数，进 Celery 结果便于排查。"""
    ended = run_runtime_task(_reap)
    if ended:
        logger.info("巡检中断了 %d 个失联的运行", len(ended))
    return {"interrupted": len(ended)}


# ---------------------------------------------------------------- 清理（第 11.5 节）


async def _delete_batch(factory: SessionFactory, delete: DeleteBatch) -> int:
    """一批一个事务：删到一半失败，已经删掉的不回滚。"""
    async with factory() as session:
        deleted = await delete(session)
        await session.commit()
    return deleted


async def _drain(run_batch: Callable[[], Awaitable[int]], *, skips: bool = False) -> int:
    """一批接一批，直到清不满一批，或者到了一次的上限。

    skips：一批里会有清不掉、跳过去的，这时清不满不说明后面没有了，一个都没清掉才停。
    """
    total = 0
    for _ in range(PURGE_MAX_BATCHES):
        done = await run_batch()
        total += done
        if done == 0 or (done < PURGE_BATCH_SIZE and not skips):
            break
    return total


async def purge_expired_runs(
    factory: SessionFactory, settings: Settings, *, now: datetime
) -> PurgeReport:
    """调试运行、任务型运行保留 runtime_run_retention_days 天；每个智能体只留最近
    runtime_debug_runs_kept_per_agent 次调试运行。还在跑、暂停中的不删。步骤随外键级联删除。

    子运行（第 28.5 节）不按这两条算，跟着父运行：前两步删掉的父运行，它的子运行在最后一步删。
    """
    before = now - timedelta(days=settings.runtime_run_retention_days)
    keep = settings.runtime_debug_runs_kept_per_agent

    async def expired(session: AsyncSession) -> int:
        return await purge_repo.delete_expired_runs(session, before=before, limit=PURGE_BATCH_SIZE)

    async def over_limit(session: AsyncSession) -> int:
        return await purge_repo.delete_excess_debug_runs(session, keep=keep, limit=PURGE_BATCH_SIZE)

    async def orphans(session: AsyncSession) -> int:
        return await purge_repo.delete_orphan_child_runs(session, limit=PURGE_BATCH_SIZE)

    return PurgeReport(
        expired=await _drain(lambda: _delete_batch(factory, expired)),
        over_limit=await _drain(lambda: _delete_batch(factory, over_limit)),
        orphans=await _drain(lambda: _delete_batch(factory, orphans)),
    )


async def _purge(ctx: RuntimeWorkerContext) -> PurgeReport:
    return await purge_expired_runs(ctx.deps.session_factory, ctx.deps.settings, now=utcnow())


@register_task("app.runtime.tasks.purge_runs")
def purge_runs() -> dict[str, int]:
    """每天一次；返回各类各删了多少条。"""
    report = run_runtime_task(_purge)
    logger.info(
        "运行清理：过期 %d 条，超出每个智能体保留数 %d 条，父运行已删的子运行 %d 条",
        report.expired,
        report.over_limit,
        report.orphans,
    )
    return asdict(report)


# ---------------------------------------------------------------- 产出文件的清理


async def _undeleted(objects: FileObjects, files: Sequence[PurgeableFile]) -> frozenset[str]:
    """删掉这些文件的对象，返回没删掉的键；整个请求失败时，全部算没删掉。"""
    keys = [file.object_key for file in files if file.object_key is not None]
    try:
        await objects.delete_objects(keys)
    except Exception as exc:
        left = exc.keys if isinstance(exc, ObjectsNotDeletedError) else keys
        logger.warning("产出文件的对象没删成，%d 个留到下次", len(left), exc_info=True)
        return frozenset(left)
    return frozenset()


async def _purge_files(
    factory: SessionFactory, objects: FileObjects, pick: PickFiles, settle: SettleFiles
) -> int:
    """清一批：先删对象再改行，删对象时不开着事务。对象没删掉的行不动，留给下一次。"""
    async with factory() as session:
        files = await pick(session)
    if not files:
        return 0
    left = await _undeleted(objects, files)
    done = [file.id for file in files if file.object_key not in left]
    if done:
        async with factory() as session:
            await settle(session, done)
            await session.commit()
    return len(done)


async def purge_expired_run_files(
    factory: SessionFactory, objects: FileObjects, *, now: datetime
) -> FilePurgeReport:
    """过了保留期的删对象、写 purged_at，行留着：下载时能说清是过期，不是不存在；
    运行已经删掉的，连行一起删。"""

    async def expired(session: AsyncSession) -> Sequence[PurgeableFile]:
        return await purge_repo.list_expired_files(session, now=now, limit=PURGE_BATCH_SIZE)

    async def mark(session: AsyncSession, file_ids: Sequence[str]) -> None:
        await purge_repo.mark_files_purged(session, file_ids, now)

    async def orphans(session: AsyncSession) -> Sequence[PurgeableFile]:
        return await purge_repo.list_orphan_files(session, limit=PURGE_BATCH_SIZE)

    return FilePurgeReport(
        expired=await _drain(lambda: _purge_files(factory, objects, expired, mark), skips=True),
        orphans=await _drain(
            lambda: _purge_files(factory, objects, orphans, purge_repo.delete_file_rows),
            skips=True,
        ),
    )


async def _purge_run_files(ctx: RuntimeWorkerContext) -> FilePurgeReport:
    storage = worker_resources().storage
    return await purge_expired_run_files(ctx.deps.session_factory, storage, now=utcnow())


@register_task("app.runtime.tasks.purge_run_files")
def purge_run_files() -> dict[str, int]:
    """每天一次，在 purge_runs 之后：它删掉的运行留下的文件，当天就能清掉。"""
    report = run_runtime_task(_purge_run_files)
    logger.info("产出文件清理：过期 %d 个，运行已删的 %d 个", report.expired, report.orphans)
    return asdict(report)
