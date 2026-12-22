"""限流、并发、熔断（docs/design/toolhub-v1.md 4.3）：execution/limits.py 的 CallLimits。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.core.http_client import CircuitOpenError
from app.core.redis import TokenBucketLimiter
from app.toolhub.execution.limits import (
    BREAKER_FAILURES,
    BREAKER_RECOVERY_SECONDS,
    SCOPE_BINDING,
    SCOPE_TOOL,
    TOKEN_WAIT_MAX_SECONDS,
    Bucket,
    CallLimits,
)
from tests.conftest import FakeAsyncRedis
from tests.helpers.toolhub_execution_fakes import ManualClock

pytestmark = pytest.mark.unit

FAR = 1e9


def _limits(clock: ManualClock, limiter: Any = None) -> CallLimits:
    return CallLimits(
        limiter=limiter, clock=clock, wall_ms=lambda: int(clock() * 1000), sleep=clock.sleep
    )


def test_bucket_key() -> None:
    assert Bucket(SCOPE_TOOL, "itl_1", 60).key == "toolhub:tool:itl_1"
    assert Bucket(SCOPE_BINDING, "bnd_1", 60).key == "toolhub:binding:bnd_1"


async def test_local_bucket_capacity_and_refill() -> None:
    clock = ManualClock()
    limits = _limits(clock)
    bucket = [Bucket(SCOPE_TOOL, "itl_1", 2)]

    assert await limits.take_tokens(bucket, deadline=FAR) is None
    assert await limits.take_tokens(bucket, deadline=FAR) is None
    assert await limits.take_tokens(bucket, deadline=FAR) == SCOPE_TOOL
    assert clock.slept == []

    clock.advance(30)
    assert await limits.take_tokens(bucket, deadline=FAR) is None


async def test_first_denied_bucket_is_reported() -> None:
    clock = ManualClock()
    limits = _limits(clock)
    buckets = [Bucket(SCOPE_BINDING, "bnd_1", 1), Bucket(SCOPE_TOOL, "itl_1", 100)]

    assert await limits.take_tokens(buckets, deadline=FAR) is None
    assert await limits.take_tokens(buckets, deadline=FAR) == SCOPE_BINDING


async def test_waits_once_when_refill_is_within_a_second() -> None:
    clock = ManualClock()
    limits = _limits(clock)
    bucket = [Bucket(SCOPE_TOOL, "itl_1", 120)]
    for _ in range(120):
        assert await limits.take_tokens(bucket, deadline=FAR) is None

    assert await limits.take_tokens(bucket, deadline=FAR) is None
    assert clock.slept == [pytest.approx(0.5)]
    assert clock.slept[0] <= TOKEN_WAIT_MAX_SECONDS


async def test_does_not_wait_past_deadline() -> None:
    clock = ManualClock()
    limits = _limits(clock)
    bucket = [Bucket(SCOPE_TOOL, "itl_1", 120)]
    for _ in range(120):
        await limits.take_tokens(bucket, deadline=FAR)

    assert await limits.take_tokens(bucket, deadline=clock() + 0.2) == SCOPE_TOOL
    assert clock.slept == []


async def test_redis_bucket_is_shared_between_instances() -> None:
    clock = ManualClock()
    redis = FakeAsyncRedis()
    first = _limits(clock, TokenBucketLimiter(redis))
    second = _limits(clock, TokenBucketLimiter(redis))
    bucket = [Bucket(SCOPE_TOOL, "itl_1", 1)]

    assert await first.take_tokens(bucket, deadline=FAR) is None
    assert await second.take_tokens(bucket, deadline=FAR) == SCOPE_TOOL


class _Broken:
    calls = 0

    async def consume(self, *_args: Any, **_kwargs: Any) -> Any:
        self.calls += 1
        raise ConnectionError("redis down")


async def test_redis_errors_fall_back_to_local_bucket() -> None:
    clock = ManualClock()
    broken = _Broken()
    limits = _limits(clock, broken)
    bucket = [Bucket(SCOPE_TOOL, "itl_1", 1)]

    assert await limits.take_tokens(bucket, deadline=FAR) is None
    assert await limits.take_tokens(bucket, deadline=FAR) == SCOPE_TOOL
    assert broken.calls == 2


async def test_slots_up_to_max_concurrency() -> None:
    clock = ManualClock()
    limits = _limits(clock)
    first = await limits.acquire_slot("itl_1", 2, deadline=FAR)
    second = await limits.acquire_slot("itl_1", 2, deadline=FAR)

    third = await limits.acquire_slot("itl_1", 2, deadline=clock() + 0.05)

    assert first is not None and second is not None
    assert third is None
    first.release()
    first.release()  # 重复 release 不会多还一个
    again = await limits.acquire_slot("itl_1", 2, deadline=clock() + 0.05)
    assert again is not None
    assert await limits.acquire_slot("itl_1", 2, deadline=clock() + 0.05) is None


async def test_waiting_slot_gets_released_one() -> None:
    clock = ManualClock()
    limits = _limits(clock)
    held = await limits.acquire_slot("itl_1", 1, deadline=FAR)
    assert held is not None

    waiter = asyncio.create_task(limits.acquire_slot("itl_1", 1, deadline=clock() + 2))
    await asyncio.sleep(0.01)
    held.release()

    assert await waiter is not None


async def test_resized_semaphore_does_not_block_new_calls() -> None:
    clock = ManualClock()
    limits = _limits(clock)
    old = await limits.acquire_slot("itl_1", 1, deadline=FAR)

    bigger = await limits.acquire_slot("itl_1", 2, deadline=clock() + 0.05)

    assert old is not None and bigger is not None
    old.release()


async def test_no_slot_when_deadline_passed() -> None:
    clock = ManualClock()
    limits = _limits(clock)

    assert await limits.acquire_slot("itl_1", 5, deadline=clock()) is None


def test_breaker_per_tool() -> None:
    clock = ManualClock()
    limits = _limits(clock)
    breaker = limits.breaker("itl_1")
    assert limits.breaker("itl_1") is breaker
    assert limits.breaker("itl_2") is not breaker

    for _ in range(BREAKER_FAILURES):
        breaker.record_failure()
    with pytest.raises(CircuitOpenError):
        breaker.ensure_allowed()
    limits.breaker("itl_2").ensure_allowed()

    clock.advance(BREAKER_RECOVERY_SECONDS + 1)
    breaker.ensure_allowed()
