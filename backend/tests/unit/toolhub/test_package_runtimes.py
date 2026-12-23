"""executor 的运行环境清单（docs/design/store-v1.md 8.3；app/toolhub/packages/runtimes.py）。

缓存 10 分钟，同时来的只问一次；取不到、清单是空的抛 RuntimeCatalogError，下一次再问。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import pytest

from app.core.transport.generated.executor.v1.executor_pb2 import (
    Distribution,
    ListRuntimesResponse,
    Runtime,
)
from app.toolhub.executor.client import RuntimesReply
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure
from app.toolhub.packages.ports import RuntimeCatalogError, RuntimeEnvironment
from app.toolhub.packages.runtimes import CACHE_SECONDS, ExecutorRuntimes
from tests.helpers.toolhub_execution_fakes import ManualClock

pytestmark = pytest.mark.unit

WAIT_SECONDS = 5
REPLY = ListRuntimesResponse(
    runtimes=[
        Runtime(
            name="python-3.13",
            python_version="3.13.1",
            distributions=[
                Distribution(name="httpx", version="0.28.1"),
                Distribution(name="Typing_Extensions", version="4.12.2"),
            ],
        )
    ]
)
ENVIRONMENT = RuntimeEnvironment(
    "python-3.13", "3.13.1", {"httpx": "0.28.1", "typing-extensions": "4.12.2"}
)
DOWN = ExecutorFailure(ExecutorCode.SANDBOX_ERROR, "连不上工具执行服务")


@dataclass
class FakeExecutor:
    """只有 list_runtimes：按顺序给回复，用完了重复最后一个；每次都先让出一次事件循环。"""

    replies: list[RuntimesReply] = field(default_factory=lambda: [REPLY])
    asked: int = 0

    async def list_runtimes(self) -> RuntimesReply:
        self.asked += 1
        reply = self.replies[min(self.asked, len(self.replies)) - 1]
        await asyncio.sleep(0)
        return reply


async def test_the_catalog_is_kept_for_ten_minutes() -> None:
    executor, clock = FakeExecutor(), ManualClock()
    runtimes = ExecutorRuntimes(executor, clock=clock)

    assert await runtimes.environments() == (ENVIRONMENT,)
    clock.advance(CACHE_SECONDS - 1)
    assert await runtimes.environments() == (ENVIRONMENT,)
    assert executor.asked == 1

    clock.advance(1)
    assert await runtimes.environments() == (ENVIRONMENT,)
    assert (executor.asked, CACHE_SECONDS) == (2, 600)


async def test_concurrent_requests_ask_once() -> None:
    executor = FakeExecutor()
    runtimes = ExecutorRuntimes(executor)

    async with asyncio.timeout(WAIT_SECONDS):
        found = await asyncio.gather(*(runtimes.environments() for _ in range(5)))

    assert found == [(ENVIRONMENT,)] * 5
    assert executor.asked == 1


@pytest.mark.parametrize("bad", [DOWN, ListRuntimesResponse()], ids=["down", "empty"])
async def test_failures_are_raised_and_not_kept(bad: RuntimesReply) -> None:
    executor = FakeExecutor(replies=[bad, REPLY])
    runtimes = ExecutorRuntimes(executor)

    async with asyncio.timeout(WAIT_SECONDS):
        failed = await asyncio.gather(
            *(runtimes.environments() for _ in range(3)), return_exceptions=True
        )

    assert [type(item) for item in failed] == [RuntimeCatalogError] * 3
    assert executor.asked == 1
    assert await runtimes.environments() == (ENVIRONMENT,)


async def test_an_expired_catalog_is_not_used_when_the_executor_is_down() -> None:
    executor, clock = FakeExecutor(replies=[REPLY, DOWN]), ManualClock()
    runtimes = ExecutorRuntimes(executor, clock=clock)
    await runtimes.environments()
    clock.advance(CACHE_SECONDS)

    with pytest.raises(RuntimeCatalogError, match="SANDBOX_ERROR"):
        await runtimes.environments()
