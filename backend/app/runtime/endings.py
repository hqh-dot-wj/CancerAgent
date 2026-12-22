"""在引擎之外结束运行（docs/design/agent-v1.md 第 5.2、14.9 节）：巡检、api 进程退出、投递失败、
引擎异常退出。

先在一个事务里改运行（带条件的 UPDATE）和还在 running 的步骤，提交以后再发 run.error：
客户端看到终态事件时，库里已经是终态。改不到的（引擎已经结束了它）不发事件。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.redis import RunEventStream
from app.core.utils import gather_bounded
from app.runtime import repo
from app.runtime.engine.events import RunErrorData, RunEventName
from app.runtime.enums import RETRYABLE_RUN_ERRORS, RunErrorCode
from app.runtime.repo import EndedRun

__all__ = [
    "INTERRUPTED_MESSAGE",
    "SHUTDOWN_MESSAGE",
    "STALE_BATCH_SIZE",
    "fail_run",
    "interrupt_local",
    "interrupt_stale",
]

logger = logging.getLogger(__name__)

INTERRUPTED_MESSAGE = "执行运行的进程已退出或失联，运行已中断"
SHUTDOWN_MESSAGE = "服务正在重启，运行已中断"
# 一次巡检最多处理这么多；更多的留给下一分钟
STALE_BATCH_SIZE = 500
PUBLISH_CONCURRENCY = 16

SessionFactory = async_sessionmaker[AsyncSession]


async def _announce(
    events: RunEventStream,
    ended: Sequence[EndedRun],
    *,
    status: str,
    code: RunErrorCode,
    message: str,
) -> None:
    """Redis 出错只记日志：库里已是终态，SSE 读不到事件时会按库里的结果合成。"""

    async def publish(run: EndedRun) -> None:
        data = RunErrorData.model_validate(
            {
                "status": status,
                "code": code,
                "message": message,
                "retryable": code in RETRYABLE_RUN_ERRORS,
                "node_id": run.node_id,
            }
        )
        key = str(run.id)
        try:
            await events.publish(key, RunEventName.RUN_ERROR.value, data.model_dump(mode="json"))
            await events.expire_stream(key)
        except Exception:
            logger.warning("运行 %s 的 run.error 没发出去", key, exc_info=True)

    await gather_bounded(ended, publish, concurrency=PUBLISH_CONCURRENCY)


async def _interrupted(
    events: RunEventStream, ended: list[EndedRun], message: str
) -> list[EndedRun]:
    await _announce(
        events, ended, status="interrupted", code=RunErrorCode.INTERRUPTED, message=message
    )
    return ended


async def interrupt_stale(
    factory: SessionFactory,
    events: RunEventStream,
    *,
    heartbeat_timeout: timedelta,
    queued_debug_timeout: timedelta,
) -> list[EndedRun]:
    """失联的运行标为中断，还开着的步骤标 failed（INTERRUPTED）；条件见 repo。"""
    async with factory() as session:
        ended = await repo.interrupt_stale_runs(
            session,
            heartbeat_timeout=heartbeat_timeout,
            queued_debug_timeout=queued_debug_timeout,
            limit=STALE_BATCH_SIZE,
            message=INTERRUPTED_MESSAGE,
        )
        await repo.fail_running_steps(
            session,
            [run.id for run in ended],
            code=RunErrorCode.INTERRUPTED,
            message=INTERRUPTED_MESSAGE,
        )
        await session.commit()
    return await _interrupted(events, ended, INTERRUPTED_MESSAGE)


async def interrupt_local(
    factory: SessionFactory, events: RunEventStream, run_ids: Sequence[uuid.UUID]
) -> list[EndedRun]:
    """api 进程正常退出时，把自己还没跑完的运行标为中断，不等巡检。"""
    async with factory() as session:
        ended = await repo.interrupt_runs(session, run_ids, message=SHUTDOWN_MESSAGE)
        await repo.fail_running_steps(
            session,
            [run.id for run in ended],
            code=RunErrorCode.INTERRUPTED,
            message=SHUTDOWN_MESSAGE,
        )
        await session.commit()
    return await _interrupted(events, ended, SHUTDOWN_MESSAGE)


async def fail_run(
    factory: SessionFactory,
    events: RunEventStream,
    run_id: uuid.UUID,
    *,
    code: RunErrorCode,
    message: str,
) -> EndedRun | None:
    """还在 queued、running 的运行改为 failed；已经结束的不动，返回 None。"""
    async with factory() as session:
        ended = await repo.fail_active_run(session, run_id, code=code, message=message)
        if ended is not None:
            await repo.fail_running_steps(session, [run_id], code=code, message=message)
        await session.commit()
    if ended is not None:
        await _announce(events, [ended], status="failed", code=code, message=message)
    return ended
