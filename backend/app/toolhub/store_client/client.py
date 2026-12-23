"""按信任的元数据下载目标文件（docs/design/store-v1.md 6.2、7.2 第 3 步）。

信任的元数据由同步任务写进 store_trusted_metadata；这里只读，不刷新，过没过期由调用方判断。

- 地址用一致快照的写法：文件名前面加 sha256。仓库更新时，正在下载的旧文件不受影响；
- 边下边限长，下完再校验长度和 sha256，对不上的不返回；
- 解析过的 targets 留在进程里，元数据变了才重新解析：它有几 MiB，目录页一次要取几十个图标；
- 同时最多 8 个下载。httpx 的同步客户端在线程里跑，不能让慢的仓库占满全进程共用的线程池。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

import anyio.to_thread
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tuf.api.exceptions import (
    DownloadError,
    DownloadLengthMismatchError,
    LengthOrHashMismatchError,
)
from tuf.api.metadata import Metadata, TargetFile, Targets

from app.core.config import Settings
from app.toolhub.execution.egress import TargetNotAllowedError
from app.toolhub.packages.ports import (
    NoTrustedIndexError,
    StoreClient,
    StoreUnreachableError,
    TargetInvalidError,
)
from app.toolhub.store_client.catalog import HASH_ALGORITHM
from app.toolhub.store_client.failures import sync_failure
from app.toolhub.store_client.fetcher import StoreAccess, check_access, open_fetcher, store_urls
from app.toolhub.store_client.refresh import TARGETS
from app.toolhub.store_tables import StoreTrustedMetadataTable

__all__ = ["TrustedStoreClient", "build_store_client"]

logger = logging.getLogger(__name__)

DOWNLOAD_SECONDS = 60.0  # 一个文件的总期限
CONCURRENT_DOWNLOADS = 8

_M = StoreTrustedMetadataTable


@dataclass(frozen=True, slots=True)
class _ParsedTargets:
    version: int
    updated_at: datetime  # 换了仓库以后版本号可能一样，所以也比写入的时间
    files: Mapping[str, TargetFile]


def _parse_targets(body: bytes) -> Mapping[str, TargetFile]:
    return Metadata[Targets].from_bytes(body).signed.targets


class TrustedStoreClient:
    """StoreClient 的实现。"""

    def __init__(
        self, settings: Settings, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._parsed: _ParsedTargets | None = None
        self._slots = asyncio.Semaphore(CONCURRENT_DOWNLOADS)

    async def fetch_target(self, path: str, *, max_bytes: int) -> bytes:
        try:
            return await self._fetch(path, max_bytes)
        except (StoreUnreachableError, TargetInvalidError):
            logger.warning("toolhub.store.download_failed", extra={"path": path}, exc_info=True)
            raise

    async def _fetch(self, path: str, max_bytes: int) -> bytes:
        target = (await self._trusted_files()).get(path)
        if target is None or HASH_ALGORITHM not in target.hashes:
            raise TargetInvalidError("签名索引里没有这个文件")
        if target.length > max_bytes:
            raise TargetInvalidError(f"文件有 {target.length} 字节，超过上限 {max_bytes}")
        _, targets_url = store_urls(self._settings)
        try:
            access = await check_access(self._settings, targets_url)
            async with self._slots:
                return await anyio.to_thread.run_sync(_download, access, targets_url, target)
        except (LengthOrHashMismatchError, DownloadLengthMismatchError) as exc:
            raise TargetInvalidError("下载的内容和签名索引里的长度、sha256 不符") from exc
        except DownloadError as exc:
            raise StoreUnreachableError(str(sync_failure(exc))) from exc
        except TargetNotAllowedError as exc:
            raise StoreUnreachableError(f"仓库的地址不能访问：{exc}") from exc

    async def _trusted_files(self) -> Mapping[str, TargetFile]:
        """同步任务最近一次信任的 targets。"""
        async with self._session_factory() as session:
            stmt = select(_M.version, _M.updated_at).where(_M.role == TARGETS)
            head = (await session.execute(stmt)).one_or_none()
            if head is None:
                raise NoTrustedIndexError("还没有同步到签名索引")
            parsed = self._parsed
            if parsed is not None and (parsed.version, parsed.updated_at) == tuple(head):
                return parsed.files
            body = await session.scalar(select(_M.body).where(_M.role == TARGETS))
        if body is None:  # 两次查询之间执行了 store reset-trust
            raise NoTrustedIndexError("签名索引刚被清掉")
        files = await anyio.to_thread.run_sync(_parse_targets, body)
        self._parsed = _ParsedTargets(head.version, head.updated_at, files)
        return files


def _download(access: StoreAccess, targets_url: str, target: TargetFile) -> bytes:
    """在线程里跑。"""
    directory, _, name = target.path.rpartition("/")
    prefixed = f"{directory}/{target.hashes[HASH_ALGORITHM]}.{name}"
    with open_fetcher(access, seconds=DOWNLOAD_SECONDS) as fetcher:
        data = fetcher.download_bytes(f"{targets_url.rstrip('/')}/{prefixed}", target.length)
    target.verify_length_and_hashes(data)
    return data


def build_store_client(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession]
) -> StoreClient | None:
    """没启用仓库时为空。构造时不连仓库、不读库。"""
    if not settings.toolhub_store_enabled:
        return None
    return TrustedStoreClient(settings, session_factory)
