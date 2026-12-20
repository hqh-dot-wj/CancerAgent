"""Redis 异步连接池、Lua 令牌桶限流器、SSE 事件流（Redis Streams）与运行取消标记。

对齐 docs/architecture.md 第 9.1、9.3、10.5 节与 ADR-15：
- 令牌桶限流器用于模型供应商/模型限流、向量入库限流与开放接口配额；登录失败计数用 peek
  先查看余量（不扣），失败时再 consume；
- SSE 事件流写入 Redis Streams（XADD），条目 ID 即 SSE event id，支持多实例断线续传；
- 运行取消通过 Redis 标记传递，运行时在每个等待点检查。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Protocol

from redis.asyncio import ConnectionPool, Redis

from app.core.cache import CacheClient
from app.core.config import Settings
from app.core.idempotency import IdempotencyStore
from app.core.locking import DistributedLockManager

# 令牌桶 Lua 的公共部分：按「上次的令牌数 + 经过的秒数 × 每秒补充数，封顶 capacity」算出此刻的
# 令牌数，再判断扣 cost 个够不够、不够时还要等多久。consume 与 peek 共用，补充公式只有这一份。
_BUCKET_STATE_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local now_ms = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local ttl_sec = tonumber(ARGV[5])

local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1])
local last_ts = tonumber(data[2])

if tokens == nil or last_ts == nil then
  tokens = capacity
else
  local elapsed = math.max(0, now_ms - last_ts) / 1000.0
  tokens = math.min(capacity, tokens + elapsed * refill_rate)
end

local allowed = 0
local retry_after_ms = 0
if tokens >= cost then
  allowed = 1
else
  local deficit = cost - tokens
  if refill_rate > 0 then
    retry_after_ms = math.ceil((deficit / refill_rate) * 1000.0)
  else
    retry_after_ms = ttl_sec * 1000
  end
end
"""

# 原子扣减：够就扣 cost 个，写回令牌数与时间戳。返回 {allowed (0|1), 扣后令牌数取整, retry_after_ms}
_RATE_LIMIT_BUCKET_LUA = (
    _BUCKET_STATE_LUA
    + """
if allowed == 1 then
  tokens = tokens - cost
end
redis.call('HSET', key, 'tokens', tostring(tokens), 'ts', tostring(now_ms))
redis.call('EXPIRE', key, ttl_sec)
return {allowed, math.floor(tokens), retry_after_ms}
"""
)

# 只查看：同一套补充公式算出此刻的令牌数，不扣减、不写回，键不存在时也不创建。
# 返回 {allowed (0|1), 当前令牌数取整, retry_after_ms}
_PEEK_BUCKET_LUA = (
    _BUCKET_STATE_LUA
    + """
return {allowed, math.floor(tokens), retry_after_ms}
"""
)

# 桶键的保留时间：补满一桶所需秒数的 2 倍（补充速率至少按每秒 0.01 个估算），最少 60 秒
_BUCKET_MIN_TTL_SECONDS = 60
_BUCKET_MIN_REFILL_RATE = 0.01
_MS_PER_SECOND = 1000
_RETRY_AFTER_DECIMALS = 3


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """令牌桶限流判定结果。"""

    allowed: bool
    remaining: int
    retry_after_seconds: float


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """从 Redis Streams 读取出的单条 SSE 运行事件。"""

    event_id: str
    event_type: str
    data: dict[str, Any]


class AsyncRedisLike(Protocol):
    """供令牌桶与 SSE 流依赖的最小 Redis 异步协议，便于单元测试注入假实现。"""

    async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any: ...
    async def xadd(
        self,
        name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> Any: ...
    async def xread(
        self,
        streams: dict[str, str],
        *,
        count: int | None = None,
        block: int | None = None,
    ) -> Any: ...
    async def expire(self, name: str, time: int) -> Any: ...
    async def set(self, name: str, value: str, *, ex: int | None = None) -> Any: ...
    async def exists(self, *names: str) -> int: ...


class TokenBucketLimiter:
    """基于 Redis Lua 的分布式令牌桶限流器。"""

    def __init__(self, client: AsyncRedisLike, *, key_prefix: str = "ratelimit") -> None:
        self._client = client
        self._key_prefix = key_prefix

    async def consume(
        self,
        bucket_id: str,
        *,
        capacity: int,
        refill_rate_per_sec: float,
        cost: int = 1,
        now_ms: int | None = None,
    ) -> RateLimitDecision:
        """够就原子地扣 cost 个令牌；不够时什么都不扣，retry_after_seconds 是还要等多久。"""
        return await self._evaluate(
            _RATE_LIMIT_BUCKET_LUA,
            bucket_id,
            capacity=capacity,
            refill_rate_per_sec=refill_rate_per_sec,
            cost=cost,
            now_ms=now_ms,
        )

    async def peek(
        self,
        bucket_id: str,
        *,
        capacity: int,
        refill_rate_per_sec: float,
        cost: int = 1,
        now_ms: int | None = None,
    ) -> RateLimitDecision:
        """只查看、不扣减、不写回：按与 consume 相同的补充公式算出此刻的令牌数。

        allowed 表示此刻扣 cost 个能否成功，remaining 是当前令牌数（向下取整），
        retry_after_seconds 与 consume 的含义相同。查看与随后的 consume 不是一个原子操作，
        并发调用方可能同时看到还有余量：需要严格上限的地方直接 consume。
        """
        return await self._evaluate(
            _PEEK_BUCKET_LUA,
            bucket_id,
            capacity=capacity,
            refill_rate_per_sec=refill_rate_per_sec,
            cost=cost,
            now_ms=now_ms,
        )

    async def _evaluate(
        self,
        script: str,
        bucket_id: str,
        *,
        capacity: int,
        refill_rate_per_sec: float,
        cost: int,
        now_ms: int | None,
    ) -> RateLimitDecision:
        if capacity <= 0 or cost <= 0:
            raise ValueError("capacity 和 cost 必须为正整数")
        ts_ms = now_ms if now_ms is not None else int(time.time() * _MS_PER_SECOND)
        refill_seconds = capacity / max(refill_rate_per_sec, _BUCKET_MIN_REFILL_RATE)
        ttl_sec = max(_BUCKET_MIN_TTL_SECONDS, int(refill_seconds * 2))
        key = f"{self._key_prefix}:{bucket_id}"
        raw = await self._client.eval(
            script, 1, key, capacity, refill_rate_per_sec, ts_ms, cost, ttl_sec
        )
        return RateLimitDecision(
            allowed=bool(int(raw[0])),
            remaining=int(raw[1]),
            retry_after_seconds=round(int(raw[2]) / _MS_PER_SECOND, _RETRY_AFTER_DECIMALS),
        )


class RunEventStream:
    """基于 Redis Streams 的智能体运行事件流与取消信号封装。"""

    def __init__(
        self,
        client: AsyncRedisLike,
        *,
        maxlen: int = 2000,
        default_ttl_seconds: int = 3600,
    ) -> None:
        self._client = client
        self._maxlen = maxlen
        self._default_ttl_seconds = default_ttl_seconds

    @staticmethod
    def stream_key(run_id: str) -> str:
        return f"run:events:{run_id}"

    @staticmethod
    def cancel_key(run_id: str) -> str:
        return f"run:cancel:{run_id}"

    async def publish(self, run_id: str, event_type: str, data: dict[str, Any]) -> str:
        """写入一条事件，返回 Redis Stream 条目 ID（直接作为 SSE event id）。"""
        entry_id = await self._client.xadd(
            self.stream_key(run_id),
            {
                "event": event_type,
                "data": json.dumps(data, ensure_ascii=False, separators=(",", ":")),
            },
            maxlen=self._maxlen,
            approximate=True,
        )
        return entry_id.decode("utf-8") if isinstance(entry_id, bytes) else str(entry_id)

    async def read(
        self,
        run_id: str,
        *,
        last_event_id: str = "0-0",
        count: int = 50,
        block_ms: int | None = None,
    ) -> list[StreamEvent]:
        """按 Last-Event-ID 顺序读取后续事件，支持多实例 SSE 断线续传。"""
        rows = await self._client.xread(
            {self.stream_key(run_id): last_event_id},
            count=count,
            block=block_ms,
        )
        events: list[StreamEvent] = []
        if not rows:
            return events

        for _stream_name, entries in rows:
            for raw_id, fields in entries:
                event_id = raw_id.decode("utf-8") if isinstance(raw_id, bytes) else str(raw_id)
                decoded_fields = {
                    (k.decode("utf-8") if isinstance(k, bytes) else str(k)): (
                        v.decode("utf-8") if isinstance(v, bytes) else str(v)
                    )
                    for k, v in fields.items()
                }
                event_type = decoded_fields.get("event", "message")
                raw_data = decoded_fields.get("data", "{}")
                parsed_data = json.loads(raw_data)
                events.append(
                    StreamEvent(event_id=event_id, event_type=event_type, data=parsed_data)
                )
        return events

    async def expire_stream(self, run_id: str, ttl_seconds: int | None = None) -> None:
        await self._client.expire(
            self.stream_key(run_id),
            ttl_seconds if ttl_seconds is not None else self._default_ttl_seconds,
        )

    async def request_cancel(self, run_id: str, *, ttl_seconds: int = 3600) -> None:
        await self._client.set(self.cancel_key(run_id), "1", ex=ttl_seconds)

    async def is_cancelled(self, run_id: str) -> bool:
        return bool(await self._client.exists(self.cancel_key(run_id)))


class RedisManager:
    """管理异步 Redis 连接池生命周期、限流器与事件流实例。"""

    def __init__(self, settings: Settings) -> None:
        self._pool: ConnectionPool = ConnectionPool.from_url(
            settings.redis_url,
            max_connections=settings.redis_max_connections,
            decode_responses=True,
            socket_connect_timeout=settings.redis_connect_timeout_seconds,
            socket_timeout=settings.redis_socket_timeout_seconds,
            health_check_interval=30,
        )
        self.client: Redis = Redis(connection_pool=self._pool)
        self.limiter = TokenBucketLimiter(self.client)  # type: ignore[arg-type]
        self.locks = DistributedLockManager(self.client)  # type: ignore[arg-type]
        self.idempotency = IdempotencyStore(
            self.client,  # type: ignore[arg-type]
            in_progress_ttl_seconds=settings.idempotency_in_progress_ttl_seconds,
        )
        self.cache = CacheClient(self.client)  # type: ignore[arg-type]
        self.run_events = RunEventStream(
            self.client,  # type: ignore[arg-type]
            maxlen=settings.sse_stream_maxlen,
            default_ttl_seconds=settings.sse_stream_ttl_seconds,
        )

    async def check_health(self) -> dict[str, str]:
        pong = await self.client.ping()
        if not pong:
            raise RuntimeError("Redis PING 未返回正常响应")
        return {"status": "ok"}

    async def aclose(self) -> None:
        await self.client.aclose()
        await self._pool.disconnect()
