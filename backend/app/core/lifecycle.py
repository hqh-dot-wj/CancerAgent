"""后台协程任务注册表与优雅停机排空管理器。

对齐 docs/architecture.md 第 9.3 节：
- 对话运行在 api 进程的后台协程中执行；
- 收到停机信号时，先等待活跃协程在宽限时间内自然收尾，超时再统一取消，
  防止未引用 task 被垃圾回收或滚动发布直接强杀流式任务。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

logger = logging.getLogger("app.lifecycle")


class BackgroundTaskRegistry:
    """追踪进程内后台协程生命周期，支持优雅停机排空。"""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closing = False

    @property
    def active_count(self) -> int:
        return len(self._tasks)

    def spawn[T](self, coro: Coroutine[Any, Any, T], *, name: str | None = None) -> asyncio.Task[T]:
        if self._closing:
            coro.close()
            raise RuntimeError("服务正在停机排空，拒绝接收新的后台协程任务")

        task: asyncio.Task[T] = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)
        return task

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(
                "Background task %s failed with unhandled exception",
                task.get_name(),
                exc_info=exc,
            )

    async def drain(self, *, timeout_seconds: float = 15.0) -> int:
        """优雅停机：等待活跃任务完成，超时则取消并返回被强制取消的任务数。"""
        self._closing = True
        if not self._tasks:
            return 0

        pending_snapshot = list(self._tasks)
        done, still_pending = await asyncio.wait(pending_snapshot, timeout=timeout_seconds)
        _ = done
        if not still_pending:
            return 0

        for task in still_pending:
            task.cancel()
        await asyncio.gather(*still_pending, return_exceptions=True)
        return len(still_pending)
