"""基于 Redis 的分布式锁（SET NX EX + Lua 校验持有者安全释放）。

用于保护跨多 API/Worker 实例的临界区：文档入库去重、向量空间蓝绿切换、组织同步等。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

from app.core.errors import AppError
from app.core.utils.ids import uuid7

_UNLOCK_IF_OWNER_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
else
  return 0
end
"""


class AsyncLockRedisLike(Protocol):
    """分布式锁所需的最小异步 Redis 协议。"""

    async def set(
        self,
        name: str,
        value: str,
        *,
        ex: int | None = None,
        nx: bool = False,
    ) -> Any: ...
    async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any: ...
    async def exists(self, *names: str) -> int: ...


class LockAcquireError(AppError):
    """未能获取分布式锁时抛出的 RFC 9457 409 冲突异常。"""

    def __init__(self, lock_name: str) -> None:
        super().__init__(
            status_code=409,
            code="RESOURCE_LOCKED",
            title="资源正在处理中",
            detail=f"资源锁 {lock_name} 已被其他任务占用，请稍后重试",
        )


class DistributedLockManager:
    """分布式锁管理器，支持立即失败或带超时轮询等待。"""

    def __init__(self, client: AsyncLockRedisLike, *, key_prefix: str = "lock") -> None:
        self._client = client
        self._prefix = key_prefix

    @asynccontextmanager
    async def acquire(
        self,
        name: str,
        *,
        ttl_seconds: int = 30,
        wait_timeout_seconds: float = 0.0,
        retry_interval_seconds: float = 0.05,
    ) -> AsyncIterator[str]:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds 必须为正整数")

        lock_key = f"{self._prefix}:{name}"
        owner_id = uuid7().hex
        deadline = time.monotonic() + max(0.0, wait_timeout_seconds)

        acquired = False
        while True:
            result = await self._client.set(lock_key, owner_id, ex=ttl_seconds, nx=True)
            if result:
                acquired = True
                break
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(retry_interval_seconds)

        if not acquired:
            raise LockAcquireError(name)

        try:
            yield owner_id
        finally:
            await self._client.eval(_UNLOCK_IF_OWNER_LUA, 1, lock_key, owner_id)

    async def is_held(self, name: str) -> bool:
        """现在有没有人拿着这把锁。只用来显示进度：要独占仍然调 acquire，查完再做会有竞争。"""
        return bool(await self._client.exists(f"{self._prefix}:{name}"))
