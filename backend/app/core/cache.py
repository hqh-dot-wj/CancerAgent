"""命名空间缓存客户端与进程内并发防击穿（singleflight）。

对齐 docs/architecture.md 第 9.2（查询向量缓存）、9.5（发布快照短时缓存）、12.3（授权缓存）节。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from app.core.utils.json_util import dumps_str, loads


class AsyncCacheRedisLike(Protocol):
    async def get(self, name: str) -> Any: ...
    async def set(self, name: str, value: str, *, ex: int | None = None) -> Any: ...
    async def delete(self, *names: str) -> Any: ...


class CacheClient:
    """带命名空间隔离、orjson 序列化与 singleflight 防击穿的异步缓存客户端。"""

    def __init__(self, client: AsyncCacheRedisLike, *, namespace: str = "cache") -> None:
        self._client = client
        self._namespace = namespace.strip(":")
        self._inflight: dict[str, asyncio.Future[Any]] = {}

    def full_key(self, key: str) -> str:
        return f"{self._namespace}:{key}"

    async def get(self, key: str) -> Any | None:
        raw = await self._client.get(self.full_key(key))
        if raw is None:
            return None
        return loads(raw)

    async def set(self, key: str, value: Any, *, ttl_seconds: int = 300) -> None:
        await self._client.set(self.full_key(key), dumps_str(value), ex=ttl_seconds)

    async def delete(self, *keys: str) -> None:
        if not keys:
            return
        await self._client.delete(*(self.full_key(k) for k in keys))

    async def get_or_set[T](
        self,
        key: str,
        loader: Callable[[], Awaitable[T]],
        *,
        ttl_seconds: int = 300,
    ) -> T:
        """读穿透缓存，并在单进程高并发 miss 时合并为一次回源（singleflight）。"""
        cached = await self.get(key)
        if cached is not None:
            return cached  # type: ignore[no-any-return]

        fkey = self.full_key(key)
        existing_future = self._inflight.get(fkey)
        if existing_future is not None:
            return await asyncio.shield(existing_future)  # type: ignore[no-any-return]

        loop = asyncio.get_running_loop()
        future: asyncio.Future[T] = loop.create_future()
        self._inflight[fkey] = future
        try:
            loaded = await loader()
            await self.set(key, loaded, ttl_seconds=ttl_seconds)
            if not future.done():
                future.set_result(loaded)
            return loaded
        except BaseException as exc:
            if not future.done():
                future.set_exception(exc)
            raise
        finally:
            self._inflight.pop(fkey, None)
