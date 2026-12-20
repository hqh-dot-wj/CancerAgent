"""UTC 时间辅助、单调时钟计时器与有界异步并发扇出工具。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime


def utcnow() -> datetime:
    """返回带 UTC 时区的当前时间。"""
    return datetime.now(tz=UTC)


def to_utc_iso(dt: datetime) -> str:
    """转为标准 UTC ISO-8601 字符串（带 Z 后缀）。"""
    aware = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return aware.isoformat().replace("+00:00", "Z")


class Timer:
    """基于 perf_counter 的轻量耗时计时器，支持上下文管理器。"""

    def __init__(self) -> None:
        self._start = time.perf_counter()
        self._end: float | None = None

    @property
    def elapsed_ms(self) -> float:
        end = self._end if self._end is not None else time.perf_counter()
        return round((end - self._start) * 1000.0, 2)

    def stop(self) -> float:
        self._end = time.perf_counter()
        return self.elapsed_ms

    def __enter__(self) -> Timer:
        self._start = time.perf_counter()
        self._end = None
        return self

    def __exit__(self, *args: object) -> None:
        self.stop()


async def gather_bounded[T, R](
    items: Iterable[T],
    worker: Callable[[T], Awaitable[R]],
    *,
    concurrency: int = 8,
) -> list[R]:
    """使用 Semaphore 控制最大并发度的异步扇出（保持输入顺序返回）。"""
    if concurrency <= 0:
        raise ValueError("concurrency 必须为正整数")

    semaphore = asyncio.Semaphore(concurrency)

    async def _run(item: T) -> R:
        async with semaphore:
            return await worker(item)

    tasks = [asyncio.create_task(_run(item)) for item in items]
    return list(await asyncio.gather(*tasks))
