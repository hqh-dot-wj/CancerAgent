"""PostgreSQL 并发测试的闸门：先由一个事务占住锁，一次发出全部调用，等它们都卡在这把锁上再开闸。

这样每个调用都确实同时在途：开闸后谁先拿到锁不确定，但后拿到锁的一定是在前一个提交之后才
继续，实现若是先读后写、锁取得太晚，这里必然两边都通过。用法：

    in_flight, results = await race_behind(lock_role_row, factory, engine, [call_a(), call_b()])
    assert in_flight == 2

tests/integration/test_iam_store_pg.py 里登录名额的并发测试用的是同一套做法。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

LOCK_WAITERS = text("SELECT count(DISTINCT pid) FROM pg_locks WHERE NOT granted")
RACE_TIMEOUT_SECONDS = 10
RACE_POLL_SECONDS = 0.01

GateLock = Callable[[AsyncSession], Awaitable[None]]


async def lock_waiters(engine: AsyncEngine) -> int:
    """每次用新连接查：在同一个事务里反复查系统视图，可能读到事务内缓存的旧状态。"""
    async with engine.connect() as conn:
        return int((await conn.execute(LOCK_WAITERS)).scalar_one())


async def wait_for_lock_waiters(
    engine: AsyncEngine, expected: int, racing: asyncio.Future[Any]
) -> int:
    """轮询到 expected 个后端都在等锁，或这批调用提前结束；返回最后一次看到的等锁人数。"""
    async with asyncio.timeout(RACE_TIMEOUT_SECONDS):
        while True:
            waiting = await lock_waiters(engine)
            if waiting >= expected or racing.done():
                return waiting
            await asyncio.sleep(RACE_POLL_SECONDS)


async def race_behind[T](
    gate_lock: GateLock,
    factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
    calls: Sequence[Awaitable[T]],
) -> tuple[int, list[T]]:
    """闸门事务执行 gate_lock 占住锁，发出 calls，等它们都卡住后回滚闸门；返回（开闸前在等锁的
    人数, 各调用的结果）。调用方断言前者等于调用数，否则不算真正并发。"""
    async with factory() as gate:
        await gate_lock(gate)
        racing = asyncio.gather(*calls)
        in_flight = await wait_for_lock_waiters(engine, len(calls), racing)
        await gate.rollback()
    results = await asyncio.wait_for(racing, RACE_TIMEOUT_SECONDS)
    return in_flight, list(results)
