"""运行期间的后台巡视（docs/design/agent-v1.md 第 14.5、14.8、14.9 节）。

每 0.5 秒查一次 Redis 取消标记、把缓冲的步骤写一批；每隔 runtime_heartbeat_interval_seconds
写一次心跳。心跳写不进去说明运行已经不是 running（巡检标成了中断），引擎随即停下。
这里出的错只记日志：巡视停了，运行还能跑完，心跳超时由巡检兜底。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.redis import RunEventStream
from app.runtime.engine.context import NodeError
from app.runtime.engine.runs import touch_heartbeat
from app.runtime.engine.steps import FLUSH_INTERVAL_SECONDS, StepBuffer
from app.runtime.enums import RunErrorCode

__all__ = ["RunControl", "Supervisor", "supervising"]

logger = logging.getLogger("app.runtime.engine")

LOST_MESSAGE = "运行已不在进行中（可能被巡检标为中断）"


class RunControl(Protocol):
    def cancel(self) -> None: ...

    def interrupt(self, error: NodeError) -> None: ...


class Supervisor:
    def __init__(
        self,
        *,
        run_id: uuid.UUID,
        events: RunEventStream,
        steps: StepBuffer,
        session_factory: async_sessionmaker[AsyncSession],
        heartbeat_seconds: float,
        control: RunControl,
    ) -> None:
        self._run_id = run_id
        self._events = events
        self._steps = steps
        self._session_factory = session_factory
        self._heartbeat_seconds = heartbeat_seconds
        self._control = control
        self._cancelled = False

    async def run(self) -> None:
        next_beat = time.monotonic() + self._heartbeat_seconds
        while True:
            await asyncio.sleep(FLUSH_INTERVAL_SECONDS)
            await self.poll_cancel()
            await self.flush_steps()
            if time.monotonic() >= next_beat:
                next_beat = time.monotonic() + self._heartbeat_seconds
                await self.beat()

    async def poll_cancel(self) -> None:
        if self._cancelled:
            return
        try:
            cancelled = await self._events.is_cancelled(str(self._run_id))
        except Exception:
            logger.warning("查取消标记失败：run=%s", self._run_id, exc_info=True)
            return
        if cancelled:
            self._cancelled = True
            self._control.cancel()

    async def flush_steps(self) -> None:
        if not self._steps.pending:
            return
        try:
            await self._steps.flush()
        except Exception:
            logger.warning("写步骤失败，下一轮再写：run=%s", self._run_id, exc_info=True)

    async def beat(self) -> None:
        try:
            alive = await touch_heartbeat(self._session_factory, self._run_id)
        except Exception:
            logger.warning("写心跳失败：run=%s", self._run_id, exc_info=True)
            return
        if not alive:
            self._control.interrupt(NodeError(RunErrorCode.INTERRUPTED, LOST_MESSAGE))


@contextlib.asynccontextmanager
async def supervising(supervisor: Supervisor) -> AsyncIterator[None]:
    """在 with 块里巡视，出块时停下。"""
    task = asyncio.create_task(supervisor.run(), name="run-supervisor")
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
