"""令牌桶 TokenBucketLimiter.peek：只查看、不扣减，与 consume 共用同一套补充公式。

FakeAsyncRedis 用 Python 模拟脚本；真脚本在 tests/integration/test_redis_limiter_and_sessions.py。
"""

from __future__ import annotations

import re

import pytest

from app.core.redis import (
    _PEEK_BUCKET_LUA,
    _RATE_LIMIT_BUCKET_LUA,
    RateLimitDecision,
    TokenBucketLimiter,
)
from tests.conftest import FakeAsyncRedis

pytestmark = pytest.mark.unit

T0 = 1_000_000
CAPACITY = 3
RATE = 1.0
FULL = RateLimitDecision(allowed=True, remaining=CAPACITY, retry_after_seconds=0.0)


async def _drain(limiter: TokenBucketLimiter, now_ms: int = T0) -> None:
    for _ in range(CAPACITY):
        decision = await limiter.consume(
            "b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=now_ms
        )
        assert decision.allowed


async def test_peek_never_takes_a_token(fake_redis: FakeAsyncRedis) -> None:
    limiter = TokenBucketLimiter(fake_redis)
    for _ in range(CAPACITY + 2):
        assert await limiter.peek("b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=T0) == (
            FULL
        )
    taken = await limiter.consume("b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=T0)
    assert taken.remaining == CAPACITY - 1
    peeked = await limiter.peek("b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=T0)
    assert (peeked.allowed, peeked.remaining) == (True, CAPACITY - 1)


async def test_peek_on_an_empty_bucket_matches_what_consume_would_say(
    fake_redis: FakeAsyncRedis,
) -> None:
    limiter = TokenBucketLimiter(fake_redis)
    await _drain(limiter)
    later = T0 + 250
    peeked = await limiter.peek("b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=later)
    consumed = await limiter.consume("b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=later)
    assert peeked == consumed == RateLimitDecision(False, 0, 0.75)


async def test_peek_applies_the_same_refill_as_consume(fake_redis: FakeAsyncRedis) -> None:
    limiter = TokenBucketLimiter(fake_redis)
    await _drain(limiter)
    later = T0 + 1500
    peeked = await limiter.peek("b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=later)
    assert peeked == RateLimitDecision(allowed=True, remaining=1, retry_after_seconds=0.0)
    # 只查看没有挪动时间戳：之后按原来的时间点继续补
    consumed = await limiter.consume("b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=later)
    assert (consumed.allowed, consumed.remaining) == (True, 0)
    capped = await limiter.peek(
        "b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=later + 60_000
    )
    assert capped == FULL


async def test_peek_cost_is_checked_like_consume(fake_redis: FakeAsyncRedis) -> None:
    limiter = TokenBucketLimiter(fake_redis)
    decision = await limiter.peek(
        "b", capacity=CAPACITY, refill_rate_per_sec=RATE, cost=CAPACITY + 1, now_ms=T0
    )
    assert decision == RateLimitDecision(allowed=False, remaining=CAPACITY, retry_after_seconds=1.0)


@pytest.mark.parametrize(("capacity", "cost"), [(0, 1), (CAPACITY, 0), (-1, 1)])
async def test_peek_rejects_invalid_arguments(
    fake_redis: FakeAsyncRedis, capacity: int, cost: int
) -> None:
    limiter = TokenBucketLimiter(fake_redis)
    with pytest.raises(ValueError, match="capacity"):
        await limiter.peek("b", capacity=capacity, refill_rate_per_sec=RATE, cost=cost)


def test_peek_script_issues_no_writes() -> None:
    """只查看的脚本只能读：不写令牌、不改过期时间、不建键。"""
    calls = set(re.findall(r"redis\.call\('([A-Z]+)'", _PEEK_BUCKET_LUA))
    assert calls == {"HMGET"}
    assert set(re.findall(r"redis\.call\('([A-Z]+)'", _RATE_LIMIT_BUCKET_LUA)) == {
        "HMGET",
        "HSET",
        "EXPIRE",
    }
