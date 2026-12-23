"""同一件事同时只做一次：读制品、取运行环境共用（docs/design/store-v1.md 7.1、8.3）。

只管同一个进程、同一个事件循环里的并发。结束就忘掉，失败也不留：下一次调用重新做。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Hashable
from typing import Any


class SingleFlight[K: Hashable, T]:
    """第一个来的起任务，做完之前来的等同一个任务，结果和异常共用。"""

    def __init__(self) -> None:
        self._running: dict[K, asyncio.Task[T]] = {}

    async def run(self, key: K, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """等的人被取消时，任务照样做完，不影响别的等待者。"""
        task = self._running.get(key)
        if task is None:
            task = asyncio.create_task(work())
            self._running[key] = task
            task.add_done_callback(lambda done: self._forget(key, done))
        return await asyncio.shield(task)

    def _forget(self, key: K, done: asyncio.Task[T]) -> None:
        del self._running[key]
        if not done.cancelled():
            done.exception()  # 等的人可能都走了：异常在这里取一次，事件循环不再报没人取
