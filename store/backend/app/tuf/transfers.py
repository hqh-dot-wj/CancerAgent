"""对象存储的批量读写：限制并发，一个出错也等全部结束，不留下还在跑的。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable

CONCURRENCY = 8


async def try_each[T, R](
    items: Iterable[T], work: Callable[[T], Awaitable[R]], *, concurrency: int = CONCURRENCY
) -> list[R | BaseException]:
    """按输入的顺序返回结果，出错的那一项是异常。"""
    semaphore = asyncio.Semaphore(concurrency)

    async def guarded(item: T) -> R:
        async with semaphore:
            return await work(item)

    return await asyncio.gather(*(guarded(item) for item in items), return_exceptions=True)


async def run_each[T](
    items: Iterable[T], work: Callable[[T], Awaitable[None]], *, concurrency: int = CONCURRENCY
) -> None:
    """有一项出错就抛第一个错误。"""
    results = await try_each(items, work, concurrency=concurrency)
    for result in results:
        if result is not None:
            raise result
