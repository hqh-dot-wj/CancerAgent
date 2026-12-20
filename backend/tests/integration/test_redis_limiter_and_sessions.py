"""真实 Redis 上的令牌桶 Lua（consume / peek）与会话事务写入。

单测里的 FakeAsyncRedis 是用 Python 模拟 Lua 和 MULTI/EXEC；这里验证真脚本、真 redis-py pipeline。
Redis 来源：环境变量 TEST_REDIS_URL → testcontainers 拉起 redis 容器（模块结束即停）。
键名都带随机前缀或随机用户 id，指向共用实例时也互不影响。
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterator

import pytest
from redis.asyncio import Redis

from app.core.config import Settings
from app.core.redis import RateLimitDecision, TokenBucketLimiter
from app.iam.sessions import RedisSessionStore, session_key, user_index_key

pytestmark = pytest.mark.integration

REDIS_IMAGE = "redis:7-alpine"
REDIS_PORT = 6379
T0 = 1_000_000
CAPACITY = 3
RATE = 1.0
# 这段时间足以让 PTTL 读数可见地变小：peek 若刷新了过期时间，读数会回到满值
TTL_PROBE_SECONDS = 0.05


@pytest.fixture(scope="module")
def redis_url() -> Iterator[str]:
    env_url = os.environ.get("TEST_REDIS_URL", "").strip()
    if env_url:
        yield env_url
        return
    redis_module = pytest.importorskip("testcontainers.redis")
    container = redis_module.RedisContainer(REDIS_IMAGE)
    container.start()
    try:
        host = container.get_container_host_ip()
        yield f"redis://{host}:{container.get_exposed_port(REDIS_PORT)}/0"
    finally:
        container.stop()


@pytest.fixture
async def client(redis_url: str) -> AsyncIterator[Redis]:
    redis = Redis.from_url(redis_url, decode_responses=True)
    try:
        yield redis
    finally:
        await redis.aclose()


def _limiter(client: Redis) -> tuple[TokenBucketLimiter, str]:
    prefix = f"test-rl-{uuid.uuid4().hex}"
    return TokenBucketLimiter(client, key_prefix=prefix), prefix


async def test_peek_on_a_fresh_bucket_reports_full_and_creates_nothing(client: Redis) -> None:
    limiter, prefix = _limiter(client)
    decision = await limiter.peek("b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=T0)
    assert decision == RateLimitDecision(allowed=True, remaining=CAPACITY, retry_after_seconds=0.0)
    assert await client.exists(f"{prefix}:b") == 0


async def test_peek_uses_the_consume_refill_without_writing(client: Redis) -> None:
    limiter, prefix = _limiter(client)
    key = f"{prefix}:b"
    for _ in range(CAPACITY):
        assert (
            await limiter.consume("b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=T0)
        ).allowed
    stored = await client.hgetall(key)
    ttl_before = await client.pttl(key)

    # 过 250ms 补回 0.25 个：不够 1 个，还差 0.75 秒；与 consume 此刻的判定一致
    empty = await limiter.peek("b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=T0 + 250)
    assert empty == RateLimitDecision(allowed=False, remaining=0, retry_after_seconds=0.75)
    # 过 1.5 秒补回 1.5 个：此刻扣 1 个能成功
    refilled = await limiter.peek(
        "b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=T0 + 1500
    )
    assert refilled == RateLimitDecision(allowed=True, remaining=1, retry_after_seconds=0.0)

    await asyncio.sleep(TTL_PROBE_SECONDS)
    await limiter.peek("b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=T0 + 1500)
    assert await client.hgetall(key) == stored  # 令牌数、时间戳都没写回
    assert await client.pttl(key) < ttl_before  # 也没有刷新过期时间

    consumed = await limiter.consume(
        "b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=T0 + 1500
    )
    assert consumed == RateLimitDecision(allowed=True, remaining=0, retry_after_seconds=0.0)
    denied = await limiter.consume(
        "b", capacity=CAPACITY, refill_rate_per_sec=RATE, now_ms=T0 + 1500
    )
    assert (denied.allowed, denied.retry_after_seconds) == (False, 0.5)


async def test_session_key_and_index_are_written_in_one_transaction(
    client: Redis, test_settings: Settings
) -> None:
    store = RedisSessionStore.from_settings(client, test_settings)
    user_id = f"usr_{uuid.uuid4().hex}"
    token, record = await store.create_session(user_id, ip="10.0.0.1", user_agent="UA/1.0")
    index = user_index_key(user_id)
    assert await client.smembers(index) == {record.session_id}
    assert 0 < await client.ttl(index) <= test_settings.session_ttl_seconds
    assert (
        0 < await client.ttl(session_key(record.session_id)) <= test_settings.session_idle_seconds
    )
    assert await store.resolve_session(token) == record

    assert await store.revoke_user_sessions(user_id) == 1
    assert await store.resolve_session(token) is None
    assert await client.exists(index) == 0
