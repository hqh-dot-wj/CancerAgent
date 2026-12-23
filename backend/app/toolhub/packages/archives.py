"""对象存储里的制品（docs/design/store-v1.md 7.1）。

- 每装一次写一个新的对象，只写一次。键用 archive_object_key 算，存在 tool_package_version 的
  object_key 里；读、删都按那一列，不重新算；
- 每次从对象存储读出来都核对 sha256：存着的内容被换掉时，宁可用不了，也不拿去执行；
- 进程内按 sha256 缓存，合计最多 64 MiB，满了先丢最久没用的；同一个制品同时只读一次；
- 单个制品最多 8 MiB（3.1）：读之前先看对象有多大，超过的不读进内存。读最多等 30 秒：boto 自己
  会重试，存储没有反应时能拖上几分钟，这段时间调用一直占着并发名额；
- 没有对象存储、没有这个对象、内容不符、读写出错，都抛 ArchiveUnavailableError，原因只进日志。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import OrderedDict
from collections.abc import Sequence

from app.core.storage import S3StorageClient, package_archive_key
from app.toolhub.packages.ports import ArchiveUnavailableError
from app.toolhub.packages.rules.limits import MIB, PACKAGE_MAX_BYTES
from app.toolhub.packages.single_flight import SingleFlight

__all__ = ["CACHE_MAX_BYTES", "ObjectArchives", "archive_object_key"]

logger = logging.getLogger(__name__)

CACHE_MAX_BYTES = 64 * MIB
ARCHIVE_MEDIA_TYPE = "application/zip"
ARCHIVE_SUFFIX = ".agentpkg"
READ_TIMEOUT_SECONDS = 30.0


def archive_object_key(package_id: str, version: str, version_id: str) -> str:
    """packages/{命名空间}/{名称}/{版本}/{版本行的 id}.agentpkg。

    同一个版本再装一次是另一个键：清理超时以后发出去的 DELETE 收不回来，晚到了也只删得到旧的那份。
    """
    directory = package_archive_key(package_id, version).removesuffix(ARCHIVE_SUFFIX)
    return f"{directory}/{version_id}{ARCHIVE_SUFFIX}"


class _ArchiveCache:
    """按 sha256 的 LRU。只在事件循环里用，每个方法中间都没有 await，不用加锁。"""

    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._total = 0
        self._items: OrderedDict[str, bytes] = OrderedDict()

    def get(self, sha256: str) -> bytes | None:
        data = self._items.get(sha256)
        if data is not None:
            self._items.move_to_end(sha256)
        return data

    def put(self, sha256: str, data: bytes) -> None:
        if sha256 in self._items:
            return
        self._items[sha256] = data
        self._total += len(data)
        while self._total > self._max_bytes:
            _, dropped = self._items.popitem(last=False)
            self._total -= len(dropped)


def _unavailable(key: str, cause: str, exc: BaseException | None = None) -> ArchiveUnavailableError:
    extra = {"object_key": key, "cause": cause}
    logger.error("toolhub.package.archive_unavailable", extra=extra, exc_info=exc)
    return ArchiveUnavailableError(cause)


class ObjectArchives:
    """PackageArchives 的实现。storage 为空时读写都抛 ArchiveUnavailableError。"""

    def __init__(self, storage: S3StorageClient | None) -> None:
        self._storage = storage
        self._cache = _ArchiveCache(CACHE_MAX_BYTES)
        self._reading: SingleFlight[tuple[str, str], bytes] = SingleFlight()

    def _require_storage(self) -> S3StorageClient:
        if self._storage is None:
            raise ArchiveUnavailableError("没有对象存储")
        return self._storage

    async def save(self, key: str, data: bytes) -> None:
        if len(data) > PACKAGE_MAX_BYTES:  # 下载时已经按这个上限挡过，到这里是调用方的错
            raise ValueError(f"制品超过 {PACKAGE_MAX_BYTES} 字节")
        storage = self._require_storage()
        try:
            await storage.put_bytes(key, data, content_type=ARCHIVE_MEDIA_TYPE)
        except Exception as exc:
            raise _unavailable(key, "save_failed", exc) from exc

    async def read(self, key: str, sha256: str) -> bytes:
        cached = self._cache.get(sha256)
        if cached is not None:
            return cached
        return await self._reading.run((key, sha256), lambda: self._checked(key, sha256))

    async def _checked(self, key: str, sha256: str) -> bytes:
        data = await self._download(key)
        if hashlib.sha256(data).hexdigest() != sha256:
            raise _unavailable(key, "sha256_mismatch")
        self._cache.put(sha256, data)
        return data

    async def _download(self, key: str) -> bytes:
        storage = self._require_storage()
        try:
            async with asyncio.timeout(READ_TIMEOUT_SECONDS):
                head = await storage.head_object(key)
                if head is not None and head.size_bytes <= PACKAGE_MAX_BYTES:
                    return await storage.get_bytes(key)
        except Exception as exc:  # 包括等太久的 TimeoutError
            raise _unavailable(key, "read_failed", exc) from exc
        raise _unavailable(key, "missing" if head is None else "too_large")

    async def delete(self, keys: Sequence[str]) -> None:
        """每个都试一次，有没删掉的最后抛出来；本来就没有的算删掉了。缓存里的不用动：按 sha256
        取的，内容不会变，没人再用自然会被挤掉。"""
        if not keys:
            return
        storage = self._require_storage()
        results = await asyncio.gather(
            *(storage.delete_object(key) for key in keys), return_exceptions=True
        )
        failed = [
            _unavailable(key, "delete_failed", result)
            for key, result in zip(keys, results, strict=True)
            if isinstance(result, BaseException)
        ]
        if failed:
            raise failed[0]
