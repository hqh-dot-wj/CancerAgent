"""pytest 公共夹具与测试基础设施（测试配置工厂与内存 FakeAsyncRedis）。"""

from __future__ import annotations

import builtins
import math
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

import pytest
from redis.exceptions import ResponseError

from app.core.config import Settings


class FakePipeline:
    """MULTI/EXEC 事务替身：命令先排队，execute() 时依次执行。

    替身的命令都不真正挂起，依次执行时不让出事件循环，别的协程插不进来：与真实事务一样原子。
    """

    def __init__(self, redis: FakeAsyncRedis) -> None:
        self._redis = redis
        self._queued: list[Callable[[], Awaitable[Any]]] = []

    def set(self, name: str, value: str, *, ex: int | None = None) -> FakePipeline:
        self._queued.append(lambda: self._redis.set(name, value, ex=ex))
        return self

    def sadd(self, name: str, *values: str) -> FakePipeline:
        self._queued.append(lambda: self._redis.sadd(name, *values))
        return self

    def expire(self, name: str, time: int) -> FakePipeline:
        self._queued.append(lambda: self._redis.expire(name, time))
        return self

    async def execute(self) -> list[Any]:
        queued, self._queued = self._queued, []
        return [await command() for command in queued]


class FakeAsyncRedis:
    """支持令牌桶、Streams、取消标记、分布式租约 ZSET 与集合（会话索引）的纯内存异步 Redis 替身。

    clock 返回单调秒数，默认 time.monotonic；会话测试传入可控时钟，让键过期跟着测试时间走。
    """

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._buckets: dict[str, tuple[float, int]] = {}
        self._streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self._kv: dict[str, str] = {}
        self._ttls: dict[str, float] = {}
        self._zsets: dict[str, dict[str, float]] = {}
        self._sets: dict[str, set[str]] = {}
        self._seq: int = 0
        self._clock: Callable[[], float] = clock or time.monotonic

    def _evict_if_expired(self, key: str) -> None:
        exp = self._ttls.get(key)
        if exp is not None and exp <= self._clock():
            self._kv.pop(key, None)
            self._zsets.pop(key, None)
            self._sets.pop(key, None)
            self._ttls.pop(key, None)

    def _key_exists(self, key: str) -> bool:
        self._evict_if_expired(key)
        return any(
            key in store
            for store in (self._kv, self._sets, self._zsets, self._streams, self._buckets)
        )

    async def eval(self, script: str, _numkeys: int, *keys_and_args: Any) -> Any:
        # 兼容分布式租约槽位获取 / 释放 Lua
        if "ZREMRANGEBYSCORE" in script:
            key = str(keys_and_args[0])
            max_conc = int(keys_and_args[1])
            now_ms = int(keys_and_args[2])
            expire_ms = int(keys_and_args[3])
            lease_id = str(keys_and_args[4])
            key_ttl_ms = int(keys_and_args[5])
            zset = self._zsets.setdefault(key, {})
            for member in [m for m, score in zset.items() if score <= now_ms]:
                del zset[member]
            if len(zset) >= max_conc:
                return 0
            zset[lease_id] = float(expire_ms)
            self._ttls[key] = self._clock() + (key_ttl_ms / 1000.0)
            return 1

        if "ZREM" in script:
            key = str(keys_and_args[0])
            lease_id = str(keys_and_args[1])
            leases = self._zsets.get(key)
            if leases is None:
                return 0
            return 1 if leases.pop(lease_id, None) is not None else 0

        # 兼容分布式锁安全释放 Lua
        if "redis.call('GET'" in script:
            lock_key = str(keys_and_args[0])
            owner = str(keys_and_args[1])
            if self._kv.get(lock_key) == owner:
                del self._kv[lock_key]
                return 1
            return 0

        key = str(keys_and_args[0])
        capacity = float(keys_and_args[1])
        refill_rate = float(keys_and_args[2])
        now_ms = int(keys_and_args[3])
        cost = float(keys_and_args[4])
        ttl_sec = int(keys_and_args[5])

        if key not in self._buckets:
            tokens = capacity
            last_ts = now_ms
        else:
            prev_tokens, prev_ts = self._buckets[key]
            elapsed = max(0, now_ms - prev_ts) / 1000.0
            tokens = min(capacity, prev_tokens + elapsed * refill_rate)
            last_ts = now_ms

        allowed = 0
        retry_after_ms = 0
        # 只查看（peek）的脚本不含 HSET：算法相同，但不扣减、不写回
        writes = "HSET" in script
        if tokens >= cost:
            allowed = 1
            if writes:
                tokens -= cost
        else:
            deficit = cost - tokens
            retry_after_ms = (
                math.ceil((deficit / refill_rate) * 1000.0) if refill_rate > 0 else ttl_sec * 1000
            )

        if writes:
            self._buckets[key] = (tokens, last_ts)
            self._ttls[key] = ttl_sec
        return [allowed, math.floor(tokens), retry_after_ms]

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        # 只模拟 MULTI/EXEC：被测代码要原子写入时必须显式要事务
        if not transaction:
            raise NotImplementedError("FakeAsyncRedis 只支持事务型 pipeline")
        return FakePipeline(self)

    async def xadd(
        self,
        name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        _ = approximate
        self._seq += 1
        entry_id = f"{self._seq}-0"
        stream = self._streams.setdefault(name, [])
        stream.append((entry_id, dict(fields)))
        if maxlen is not None and len(stream) > maxlen:
            del stream[: len(stream) - maxlen]
        return entry_id

    async def xread(
        self,
        streams: dict[str, str],
        *,
        count: int | None = None,
        block: int | None = None,
    ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
        _ = block
        results: list[tuple[str, list[tuple[str, dict[str, str]]]]] = []
        for stream_name, last_id in streams.items():
            last_seq = int(last_id.split("-")[0])
            matched = [
                (eid, fields)
                for eid, fields in self._streams.get(stream_name, [])
                if int(eid.split("-")[0]) > last_seq
            ]
            if count is not None:
                matched = matched[:count]
            if matched:
                results.append((stream_name, matched))
        return results

    async def expire(self, name: str, time: int) -> bool:
        # 与 Redis 一致：键不存在时返回 False，不留下悬空的过期时间
        if not self._key_exists(name):
            return False
        self._ttls[name] = self._clock() + time
        return True

    async def ttl(self, name: str) -> int:
        """剩余秒数；键不存在 -2，没有过期时间 -1（与 Redis 一致）。"""
        if not self._key_exists(name):
            return -2
        exp = self._ttls.get(name)
        if exp is None:
            return -1
        return max(0, round(exp - self._clock()))

    async def get(self, name: str) -> str | None:
        self._evict_if_expired(name)
        return self._kv.get(name)

    async def mget(self, keys: str | Iterable[str], *args: str) -> list[str | None]:
        names = [keys] if isinstance(keys, str) else list(keys)
        names.extend(args)
        _require_args("mget", names)
        for n in names:
            self._evict_if_expired(n)
        return [self._kv.get(n) for n in names]

    async def delete(self, *names: str) -> int:
        deleted = 0
        for n in set(names):
            self._evict_if_expired(n)
            found = n in self._kv or n in self._sets
            self._kv.pop(n, None)
            self._sets.pop(n, None)
            self._ttls.pop(n, None)
            deleted += int(found)
        return deleted

    async def set(
        self,
        name: str,
        value: str,
        *,
        ex: int | None = None,
        nx: bool = False,
        xx: bool = False,
    ) -> bool:
        self._evict_if_expired(name)
        if nx and name in self._kv:
            return False
        if xx and name not in self._kv:
            return False
        self._kv[name] = value
        if ex is not None:
            self._ttls[name] = self._clock() + ex
        return True

    async def exists(self, *names: str) -> int:
        count = 0
        for n in names:
            self._evict_if_expired(n)
            if n in self._kv or n in self._sets:
                count += 1
        return count

    async def sadd(self, name: str, *values: str) -> int:
        _require_args("sadd", values)
        self._evict_if_expired(name)
        members = self._sets.setdefault(name, set())
        before = len(members)
        members.update(values)
        return len(members) - before

    async def srem(self, name: str, *values: str) -> int:
        _require_args("srem", values)
        self._evict_if_expired(name)
        members = self._sets.get(name)
        if members is None:
            return 0
        before = len(members)
        members.difference_update(values)
        removed = before - len(members)
        if not members:
            # Redis 不保留空集合：最后一个成员移除后键随之消失
            del self._sets[name]
            self._ttls.pop(name, None)
        return removed

    async def smembers(self, name: str) -> builtins.set[str]:
        self._evict_if_expired(name)
        return set(self._sets.get(name, ()))


def _require_args(command: str, args: Iterable[str]) -> None:
    # 真实 Redis 对空参数报错，替身同样报错，避免被测代码漏掉空列表判断
    if not list(args):
        raise ResponseError(f"wrong number of arguments for '{command}' command")


@pytest.fixture
def fake_redis() -> FakeAsyncRedis:
    return FakeAsyncRedis()


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="dev",
        database_url="postgresql+psycopg://agent:test@localhost:5432/agent_test",
        redis_url="redis://localhost:6379/0",
        encryption_master_key="a" * 40,  # type: ignore[arg-type]
        encryption_master_key_version=1,
        session_secret_key="b" * 40,  # type: ignore[arg-type]
        metrics_enabled=True,
    )
