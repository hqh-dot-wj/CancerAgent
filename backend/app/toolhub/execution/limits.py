"""调用前的限流、并发和熔断（docs/design/toolhub-v1.md 4.3，归 B2）。

- 限流：core 的 TokenBucketLimiter。工具一个桶 toolhub:tool:{id}，容量是 rate_limit_per_minute，
  每秒补 rate_limit_per_minute / 60 个；绑定设了限流时再加一个桶 toolhub:binding:{id}，先扣绑定的。
  令牌不够时，要等的时间不超过 1 秒（也不超过截止时刻）就等一次再试，还不够就算限流。
  没有 Redis 或 Redis 出错时退回进程内的桶（只限本进程），记一条警告；
- 并发：每个工具每个进程一个 asyncio.Semaphore(max_concurrency)，最多等 5 秒（也不超过截止时刻）。
  管理员改了 max_concurrency 时换一个新的信号量，正在跑的调用还回旧的那个；
- 熔断：每个工具每个进程一个 core 的 CircuitBreaker，连续 5 次失败后断开 30 秒。哪些结果算失败
  按工具类型分两套，都在这里：MCP 按失败类别（连接失败、5xx、超时，MCP_BREAKER_FAILURES）；
  函数工具按 executor 的错误码（executor-v1.md 10.5，EXECUTOR_BREAKER_FAILURES）：SANDBOX_*
  （连不上、503 也映射成 SANDBOX_ERROR）和超时算失败，用户代码抛的异常、输出不合格都不算。

ToolhubService 一个进程一份（api 挂在 app.state 上，worker 的 runtime 缓存一份），这里的进程内状态
就是每个进程一份。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from app.core.http_client import CircuitBreaker
from app.core.redis import RateLimitDecision, TokenBucketLimiter
from app.toolhub.executor.errors import ExecutorCode

__all__ = [
    "BREAKER_FAILURES",
    "BREAKER_RECOVERY_SECONDS",
    "CONCURRENCY_WAIT_SECONDS",
    "EXECUTOR_BREAKER_FAILURES",
    "MCP_BREAKER_FAILURES",
    "SCOPE_BINDING",
    "SCOPE_TOOL",
    "TOKEN_WAIT_MAX_SECONDS",
    "Bucket",
    "CallLimits",
    "ClaimStore",
    "Slot",
]

logger = logging.getLogger(__name__)

TOKEN_WAIT_MAX_SECONDS = 1.0
CONCURRENCY_WAIT_SECONDS = 5.0
BREAKER_FAILURES = 5
BREAKER_RECOVERY_SECONDS = 30.0
# 计入熔断的失败（4.3）：MCP 按 mcp/contracts.py 的失败类别，函数工具按 executor 的错误码
# （SANDBOX_*；连不上 executor 也映射成 SANDBOX_ERROR；超时）。用户代码的异常、输出不合格不计
MCP_BREAKER_FAILURES = frozenset({"connection", "server", "timeout"})
EXECUTOR_BREAKER_FAILURES = frozenset(
    code.value
    for code in (ExecutorCode.SANDBOX_BUSY, ExecutorCode.SANDBOX_ERROR, ExecutorCode.TIMEOUT)
)
_SECONDS_PER_MINUTE = 60
_MS_PER_SECOND = 1000

# ap_toolhub_rate_limited_total 的 scope
SCOPE_TOOL = "tool"
SCOPE_BINDING = "binding"


class ClaimStore(Protocol):
    """去重键用的 SET NX EX（redis.asyncio.Redis、测试的 FakeAsyncRedis 都满足）。"""

    def set(
        self, name: str, value: str, *, ex: int | None = ..., nx: bool = ...
    ) -> Awaitable[Any]: ...


@dataclass(frozen=True, slots=True)
class Bucket:
    scope: str  # SCOPE_TOOL 或 SCOPE_BINDING
    owner_id: str  # 工具或绑定的 id
    per_minute: int

    @property
    def key(self) -> str:
        return f"toolhub:{self.scope}:{self.owner_id}"


class _LocalBuckets:
    """没有 Redis 时的进程内令牌桶，公式同 core 的 Lua 脚本。"""

    def __init__(self) -> None:
        self._state: dict[str, tuple[float, float]] = {}

    def consume(self, bucket: Bucket, now: float) -> RateLimitDecision:
        capacity = float(bucket.per_minute)
        rate = capacity / _SECONDS_PER_MINUTE
        tokens, last = self._state.get(bucket.key, (capacity, now))
        tokens = min(capacity, tokens + max(0.0, now - last) * rate)
        allowed = tokens >= 1
        if allowed:
            tokens -= 1
        self._state[bucket.key] = (tokens, now)
        retry_after = 0.0 if allowed else (1 - tokens) / rate
        return RateLimitDecision(
            allowed=allowed, remaining=int(tokens), retry_after_seconds=retry_after
        )


class Slot:
    """占到的一个并发名额；release 只能调一次。"""

    def __init__(self, semaphore: asyncio.Semaphore) -> None:
        self._semaphore: asyncio.Semaphore | None = semaphore

    def release(self) -> None:
        if self._semaphore is not None:
            self._semaphore.release()
            self._semaphore = None


class CallLimits:
    """一个 ToolhubService 的限流器、信号量和熔断器。clock 是单调时钟，wall_ms 给 Redis 桶用。"""

    def __init__(
        self,
        *,
        limiter: TokenBucketLimiter | None,
        clock: Callable[[], float] = time.monotonic,
        wall_ms: Callable[[], int] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._limiter = limiter
        self._clock = clock
        self._wall_ms = wall_ms or (lambda: int(time.time() * _MS_PER_SECOND))
        self._sleep = sleep
        self._local = _LocalBuckets()
        self._semaphores: dict[str, tuple[int, asyncio.Semaphore]] = {}
        self._breakers: dict[str, CircuitBreaker] = {}

    # ------------------------------------------------------------ 熔断

    def breaker(self, tool_id: str) -> CircuitBreaker:
        breaker = self._breakers.get(tool_id)
        if breaker is None:
            breaker = CircuitBreaker(
                f"toolhub:{tool_id}",
                failure_threshold=BREAKER_FAILURES,
                recovery_timeout_seconds=BREAKER_RECOVERY_SECONDS,
                clock=self._clock,
            )
            self._breakers[tool_id] = breaker
        return breaker

    # ------------------------------------------------------------ 限流

    async def _consume(self, bucket: Bucket) -> RateLimitDecision:
        if self._limiter is not None:
            try:
                return await self._limiter.consume(
                    bucket.key,
                    capacity=bucket.per_minute,
                    refill_rate_per_sec=bucket.per_minute / _SECONDS_PER_MINUTE,
                    now_ms=self._wall_ms(),
                )
            except Exception:
                logger.warning("toolhub.rate_limit.redis_unavailable", exc_info=True)
        return self._local.consume(bucket, self._clock())

    async def _take(self, bucket: Bucket, deadline: float) -> bool:
        decision = await self._consume(bucket)
        if decision.allowed:
            return True
        wait = decision.retry_after_seconds
        if wait > TOKEN_WAIT_MAX_SECONDS or self._clock() + wait >= deadline:
            return False
        await self._sleep(wait)
        return (await self._consume(bucket)).allowed

    async def take_tokens(self, buckets: Sequence[Bucket], *, deadline: float) -> str | None:
        """按顺序每个桶扣一个令牌；返回被限流的 scope，都扣到了返回 None。"""
        for bucket in buckets:
            if not await self._take(bucket, deadline):
                return bucket.scope
        return None

    # ------------------------------------------------------------ 并发

    def _semaphore(self, tool_id: str, max_concurrency: int) -> asyncio.Semaphore:
        size = max(1, max_concurrency)
        current = self._semaphores.get(tool_id)
        if current is None or current[0] != size:
            current = (size, asyncio.Semaphore(size))
            self._semaphores[tool_id] = current
        return current[1]

    async def acquire_slot(
        self, tool_id: str, max_concurrency: int, *, deadline: float
    ) -> Slot | None:
        """等一个并发名额，最多等 5 秒（也不超过截止时刻）；等不到返回 None。"""
        semaphore = self._semaphore(tool_id, max_concurrency)
        wait = min(CONCURRENCY_WAIT_SECONDS, deadline - self._clock())
        if wait <= 0:
            return None
        try:
            async with asyncio.timeout(wait):
                await semaphore.acquire()
        except TimeoutError:
            return None
        return Slot(semaphore)
