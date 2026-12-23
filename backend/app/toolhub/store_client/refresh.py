"""刷新签名元数据，变了再下载目录和吊销清单（docs/design/store-v1.md 5.5、6.2 第 2–5 步）。

都是同步代码，由 sync.py 放到线程里跑。不碰数据库；失败时只抛 StoreSyncFailedError。

库里信任的元数据写进临时目录，ngclient 拿它当本地缓存，版本号回退就是和它比出来的。库里还没有时，从
TOOLHUB_STORE_ROOT_FILE 开始信任。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from tuf.api.exceptions import DownloadError, RepositoryError
from tuf.api.metadata import Metadata, TargetFile
from tuf.ngclient import Updater, UpdaterConfig

from app.core.config import Settings
from app.toolhub.enums import StoreSyncError
from app.toolhub.store_client.catalog import HASH_ALGORITHM, IndexRows, build_rows
from app.toolhub.store_client.documents import read_catalog, read_revocations
from app.toolhub.store_client.failures import IndexInvalidError, StoreSyncFailedError, sync_failure
from app.toolhub.store_client.fetcher import StoreAccess, StoreFetcher, open_fetcher, store_urls

__all__ = ["ROLES", "FetchedIndex", "KnownIndex", "fetch_index"]

_MIB = 1024 * 1024
ROOT, TIMESTAMP, SNAPSHOT, TARGETS = ROLES = ("root", "timestamp", "snapshot", "targets")
CATALOG_PATH = "catalog/v1/index.json"
REVOCATIONS_PATH = "revocations/v1/index.json"
CATALOG_MAX_BYTES = 32 * _MIB
REVOCATIONS_MAX_BYTES = 16 * _MIB
# 一次同步里下载的总期限，要比锁的过期时间短，留出写库的时间
DOWNLOAD_SECONDS = 240.0
_CONFIG = UpdaterConfig(
    max_root_rotations=32,
    root_max_length=_MIB,
    timestamp_max_length=_MIB,
    snapshot_max_length=_MIB,
    targets_max_length=16 * _MIB,
)


@dataclass(frozen=True, slots=True)
class KnownIndex:
    """上次同步成功后存在库里的。从没同步成功过，或者重置过信任时都是空的。"""

    bodies: Mapping[str, bytes]  # 角色 → 元数据原文
    catalog_sha256: str | None
    revocations_sha256: str | None


@dataclass(frozen=True, slots=True)
class FetchedIndex:
    """校验过的一份签名索引。"""

    bodies: Mapping[str, bytes]
    versions: Mapping[str, int]
    expires_at: datetime  # 四个角色里最早的
    catalog_sha256: str
    revocations_sha256: str
    rows: IndexRows | None  # 目录和吊销清单都没变时为空，两张表不用动


def fetch_index(settings: Settings, access: StoreAccess, known: KnownIndex) -> FetchedIndex:
    try:
        with (
            open_fetcher(access, seconds=DOWNLOAD_SECONDS) as fetcher,
            TemporaryDirectory(prefix="toolhub-store-") as name,
        ):
            directory = Path(name)
            updater = _refreshed_updater(settings, known, fetcher, directory)
            return _read_index(updater, known, directory)
    except (RepositoryError, DownloadError) as exc:
        raise sync_failure(exc) from exc


def _initial_root(settings: Settings) -> bytes:
    try:
        return Path(settings.toolhub_store_root_file or "").read_bytes()
    except OSError as exc:
        raise StoreSyncFailedError(
            StoreSyncError.STORE_METADATA_INVALID, "读不到 TOOLHUB_STORE_ROOT_FILE 指定的文件"
        ) from exc


def _refreshed_updater(
    settings: Settings, known: KnownIndex, fetcher: StoreFetcher, directory: Path
) -> Updater:
    metadata_url, targets_url = store_urls(settings)
    for role, body in known.bodies.items():
        (directory / f"{role}.json").write_bytes(body)
    updater = Updater(
        str(directory),
        metadata_url,
        target_base_url=targets_url,
        fetcher=fetcher,
        config=_CONFIG,
        bootstrap=known.bodies.get(ROOT) or _initial_root(settings),
    )
    updater.refresh()
    return updater


def _index_target(targets: Mapping[str, TargetFile], path: str) -> TargetFile:
    target = targets.get(path)
    if target is None or HASH_ALGORITHM not in target.hashes:
        raise IndexInvalidError(f"签名索引里没有 {path}")
    return target


def _read_index(updater: Updater, known: KnownIndex, directory: Path) -> FetchedIndex:
    bodies = {role: (directory / f"{role}.json").read_bytes() for role in ROLES}
    signed = {role: Metadata[Any].from_bytes(body).signed for role, body in bodies.items()}
    targets: Mapping[str, TargetFile] = signed[TARGETS].targets
    catalog = _index_target(targets, CATALOG_PATH)
    revocations = _index_target(targets, REVOCATIONS_PATH)
    hashes = (catalog.hashes[HASH_ALGORITHM], revocations.hashes[HASH_ALGORITHM])
    rows = None
    # 只变了一份也两份都取：两张表是按它们合起来算的
    if hashes != (known.catalog_sha256, known.revocations_sha256):
        rows = build_rows(
            read_catalog(_download(updater, catalog, CATALOG_MAX_BYTES, directory)),
            read_revocations(_download(updater, revocations, REVOCATIONS_MAX_BYTES, directory)),
            targets,
        )
    return FetchedIndex(
        bodies=bodies,
        versions={role: item.version for role, item in signed.items()},
        expires_at=min(item.expires for item in signed.values()),
        catalog_sha256=hashes[0],
        revocations_sha256=hashes[1],
        rows=rows,
    )


def _download(updater: Updater, target: TargetFile, limit: int, directory: Path) -> bytes:
    """长度和 sha256 由 download_target 校验。"""
    if target.length > limit:
        raise IndexInvalidError(f"{target.path} 超过 {limit // _MIB} MiB")
    path = updater.download_target(target, str(directory / "download"))
    return Path(path).read_bytes()
