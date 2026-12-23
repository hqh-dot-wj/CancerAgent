"""技能用到的对象存储：工作区快照、输入和产出的文件（docs/design/store-v1.md 10.1、10.5）。

- 读写一次最多等 30 秒：boto 自己会重试，存储没有反应时能拖上几分钟，这段时间会话的锁、工具的并发
  名额都占着；
- 没有配对象存储、读写出错都换成 WorkspaceUnavailableError，原因只进日志；
- 删除（discard、discard_from、clear）是做完以后的清理，删不掉只记日志，不抛。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence

from app.core.storage import ObjectNotFoundError, S3StorageClient, StoredObjectInfo
from app.toolhub.skills.errors import WorkspaceUnavailableError

__all__ = ["STORAGE_SECONDS", "SkillObjects"]

logger = logging.getLogger(__name__)

STORAGE_SECONDS = 30.0
_NOT_CONFIGURED = "没有配置对象存储，技能的工作区和文件用不了"
_MISSING = "对象存储里已经没有要用的文件"
_READ_FAILED = "从对象存储读文件失败，请稍后再试"
_WRITE_FAILED = "往对象存储写文件失败，请稍后再试"


class SkillObjects:
    def __init__(self, storage: S3StorageClient | None) -> None:
        self._storage = storage

    def require(self) -> S3StorageClient:
        if self._storage is None:
            raise WorkspaceUnavailableError(_NOT_CONFIGURED)
        return self._storage

    async def read(self, key: str) -> bytes:
        storage = self.require()
        try:
            async with asyncio.timeout(STORAGE_SECONDS):
                return await storage.get_bytes(key)
        except ObjectNotFoundError as exc:
            logger.error("toolhub.skill.object_missing", extra={"object_key": key})
            raise WorkspaceUnavailableError(_MISSING) from exc
        except Exception as exc:  # 包括等太久的 TimeoutError
            logger.error("toolhub.skill.read_failed", extra={"object_key": key}, exc_info=True)
            raise WorkspaceUnavailableError(_READ_FAILED) from exc

    async def write(self, key: str, data: bytes, *, media_type: str) -> StoredObjectInfo:
        storage = self.require()
        try:
            async with asyncio.timeout(STORAGE_SECONDS):
                return await storage.put_bytes(key, data, content_type=media_type)
        except Exception as exc:
            logger.error("toolhub.skill.write_failed", extra={"object_key": key}, exc_info=True)
            raise WorkspaceUnavailableError(_WRITE_FAILED) from exc

    async def discard(self, keys: Sequence[str]) -> None:
        """每个都试一次；本来就没有的不算错。"""
        results = await asyncio.gather(*(self._delete(key) for key in keys), return_exceptions=True)
        for key, result in zip(keys, results, strict=True):
            if isinstance(result, Exception):
                extra = {"object_key": key}
                logger.warning("toolhub.skill.delete_failed", extra=extra, exc_info=result)

    async def discard_from(self, prefix: str, unwanted: Callable[[str], bool]) -> None:
        """列出前缀下的对象，删掉其中不要的。"""
        try:
            async with asyncio.timeout(STORAGE_SECONDS):
                keys = await self.require().list_keys(prefix)
        except Exception:
            extra = {"object_prefix": prefix}
            logger.warning("toolhub.skill.list_failed", extra=extra, exc_info=True)
            return
        await self.discard([key for key in keys if unwanted(key)])

    async def _delete(self, key: str) -> None:
        async with asyncio.timeout(STORAGE_SECONDS):
            await self.require().delete_object(key)

    async def clear(self, prefix: str) -> bool:
        """删掉前缀下的全部对象，返回删没删干净：个别没删掉的，存储也会抛错。"""
        try:
            async with asyncio.timeout(STORAGE_SECONDS):
                await self.require().delete_prefix(prefix)
        except Exception:
            extra = {"object_prefix": prefix}
            logger.warning("toolhub.skill.delete_failed", extra=extra, exc_info=True)
            return False
        return True
