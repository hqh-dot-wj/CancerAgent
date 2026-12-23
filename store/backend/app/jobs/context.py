"""任务处理函数的上下文和约定（docs/design/store-v1.md 4.1）。

处理函数抛异常就算失败：按退避重试，次数用完后任务记成 failed。JobRun.is_last 为真时是最后一次，
要给业务一个结局的（如检查出错算驳回）在这一次里写。处理函数自己开事务，要能重复执行。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.checker.contracts import CheckRunner
from app.config import StoreSettings
from app.ids import utcnow
from app.publishers.dns import TxtResolver
from app.storage import PackageStorage
from app.tuf.signers import SignerProvider


@dataclass(frozen=True, slots=True)
class JobContext:
    settings: StoreSettings
    session_factory: async_sessionmaker[AsyncSession]
    storage: PackageStorage
    checker: CheckRunner
    dns: TxtResolver
    signers: SignerProvider
    clock: Callable[[], datetime] = utcnow


@dataclass(frozen=True, slots=True)
class JobRun:
    """attempt 是这一轮的第几次，从 1 起；排着的时候并进了新的变动，就重新从 1 数。"""

    payload: Mapping[str, Any]
    attempt: int
    is_last: bool


type JobHandler = Callable[[JobContext, JobRun], Awaitable[None]]
