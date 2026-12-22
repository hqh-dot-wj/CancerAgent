"""执行侧的短会话和共用依赖（docs/design/toolhub-v1.md 8.1，归 B2）。

runtime 调用时不在请求事务里：每个方法自己开一个只读的短会话，读完就关；写 last_call_error、
next_sync_at 另开一个短会话，写完提交。只读用 postgresql_readonly（psycopg 以 BEGIN READ ONLY
开事务，连接还回连接池时复原），和 app/iam/audit_query.py 一样。
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.crypto import EnvelopeCipher
from app.toolhub.execution.metrics import ExecutionMetrics
from app.toolhub.execution.rows import ExecutionRepository

__all__ = ["ExecutionBase", "Reader", "RepoFactory"]

type RepoFactory = Callable[[AsyncSession], ExecutionRepository]


@dataclass(frozen=True, slots=True)
class Reader:
    session_factory: async_sessionmaker[AsyncSession]
    repo_factory: RepoFactory

    @asynccontextmanager
    async def read(self) -> AsyncIterator[tuple[AsyncSession, ExecutionRepository]]:
        """只读的短会话；会话本身也给出去（发布人的授权查询要用同一个会话）。"""
        async with self.session_factory() as session:
            await session.connection(execution_options={"postgresql_readonly": True})
            yield session, self.repo_factory(session)

    @asynccontextmanager
    async def write(self) -> AsyncIterator[ExecutionRepository]:
        """写的短会话，块里没出错就提交。"""
        async with self.session_factory() as session:
            yield self.repo_factory(session)
            await session.commit()


@dataclass(frozen=True, slots=True)
class ExecutionBase:
    """调用、HTTP 请求共用的依赖。clock 是单调时钟，和 ctx.deadline 同一个基准。"""

    settings: Settings
    cipher: EnvelopeCipher
    reader: Reader
    metrics: ExecutionMetrics
    clock: Callable[[], float] = field(default=time.monotonic)
