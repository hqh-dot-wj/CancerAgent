"""测并发时等一个请求走到锁前面。"""

from __future__ import annotations

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

DEADLINE_SECONDS = 10
# 只看自己这个库：TEST_DATABASE_URL 指着共用的实例时，别的库也可能有人在等锁
_WAITING = text("""
    SELECT count(*) FROM pg_stat_activity
    WHERE datname = current_database() AND wait_event_type = 'Lock'
""")


async def wait_until_blocked(db: async_sessionmaker[AsyncSession]) -> None:
    """等到有一条语句在等锁。"""
    async with asyncio.timeout(DEADLINE_SECONDS), db() as session:
        while not await session.scalar(_WAITING):
            # 同一个事务里读到的是同一份统计，结束了再看
            await session.rollback()
            await asyncio.sleep(0.02)
