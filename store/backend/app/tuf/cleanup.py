"""清理公开桶（docs/design/store-v1.md 4.8、5.2）。在改元数据的锁里跑，删不掉只记日志，下次再清。

- 吊销的版本：制品、README、图标都删掉，制品在私有桶里有一份归档；
- 旧的 targets、snapshot、目录、吊销清单：被新版本替换满保留期以后删，免得正在同步的客户端读不到；
- root 一律保留，客户端要从自己信任的那一版逐个往前走。不认识的文件不碰。
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import TufRole, VersionStatus
from app.packages.tables import PackageVersionTable
from app.storage import Bucket
from app.tuf.layout import (
    CATALOG_PATH,
    METADATA_PREFIX,
    PACKAGE_FILES_PREFIX,
    REVOCATIONS_PATH,
    metadata_key,
    package_directory,
    target_key,
)
from app.tuf.state import SigningContext
from app.tuf.tables import TufMetadataTable
from app.tuf.transfers import run_each, try_each

logger = logging.getLogger(__name__)

VERSIONED_METADATA = re.compile(rf"{METADATA_PREFIX}(\d+)\.(targets|snapshot)\.json")


@dataclass(frozen=True, slots=True)
class _RevokedFiles:
    """一个吊销的版本留在公开桶里的文件。archive 是制品在私有桶里的键。"""

    keys: tuple[str, ...]
    archive: str


async def _delete_public(ctx: SigningContext, keys: Collection[str]) -> bool:
    """全部删掉才返回真。"""
    results = await try_each(keys, lambda key: ctx.storage.delete(Bucket.PUBLIC, key))
    failures = [result for result in results if result is not None]
    if failures:
        logger.warning("公开桶里有 %d 个文件没删掉，下次再清", len(failures), exc_info=failures[0])
    return not failures


async def _archive(ctx: SigningContext, files: _RevokedFiles) -> None:
    """私有桶里本来就有上传的那一份；万一没有，删公开的之前先存一份。"""
    if files.archive in await ctx.storage.list_keys(Bucket.PRIVATE, files.archive):
        return
    artifact = next((key for key in files.keys if key.endswith(".agentpkg")), None)
    if artifact is not None:
        data = await ctx.storage.get(Bucket.PUBLIC, artifact)
        await ctx.storage.put(Bucket.PRIVATE, files.archive, data)


async def _remove(ctx: SigningContext, files: _RevokedFiles) -> None:
    await _archive(ctx, files)
    await _delete_public(ctx, files.keys)


async def _list_revoked_files(ctx: SigningContext) -> list[_RevokedFiles]:
    async with ctx.session_factory() as session:
        result = await session.execute(
            select(
                PackageVersionTable.package_id,
                PackageVersionTable.version,
                PackageVersionTable.object_key,
            ).where(PackageVersionTable.status == VersionStatus.REVOKED.value)
        )
        revoked = result.all()
    if not revoked:
        return []
    by_directory: dict[str, list[str]] = defaultdict(list)
    keys = await ctx.storage.list_keys(Bucket.PUBLIC, PACKAGE_FILES_PREFIX)
    for key in keys:
        by_directory[key.rpartition("/")[0]].append(key)
    found = [
        _RevokedFiles(tuple(by_directory[f"targets/{package_directory(package_id, version)}"]), key)
        for package_id, version, key in revoked
    ]
    return [files for files in found if files.keys]


async def sweep_revoked(ctx: SigningContext) -> None:
    """按数据库里全部吊销的版本清，不只清这一次的：上次没删掉的也在里面。"""
    try:
        revoked = await _list_revoked_files(ctx)
        await run_each(revoked, lambda files: _remove(ctx, files))
    except Exception:
        logger.warning("吊销的文件没有清干净，下次发布或重签时再清", exc_info=True)


@dataclass(frozen=True, slots=True)
class _Version:
    role: TufRole
    version: int


async def _list_expired(session: AsyncSession, cutoff: datetime) -> set[_Version]:
    """被下一个上线版本替换的时间早于 cutoff 的；没上线过的按签名时间算。"""
    table = TufMetadataTable
    replaced_at = func.min(table.published_at).over(
        partition_by=table.role, order_by=table.version, rows=(1, None)
    )
    versions = select(
        table.role, table.version, table.signed_at, table.published_at, replaced_at.label("gone_at")
    ).where(table.role.in_([TufRole.TARGETS.value, TufRole.SNAPSHOT.value]))
    inner = versions.subquery()
    unused = inner.c.published_at.is_(None) & (inner.c.signed_at < cutoff)
    replaced = inner.c.published_at.is_not(None) & (inner.c.gone_at < cutoff)
    rows = await session.execute(select(inner.c.role, inner.c.version).where(unused | replaced))
    return {_Version(TufRole(role), version) for role, version in rows}


async def _list_documents(session: AsyncSession, versions: Collection[int]) -> set[str]:
    """这几版 targets 指着的目录和吊销清单在公开桶里的键。"""
    body = cast(func.convert_from(TufMetadataTable.body, "UTF8"), JSONB)
    digests = [
        body[("signed", "targets", path, "hashes", "sha256")].astext
        for path in (CATALOG_PATH, REVOCATIONS_PATH)
    ]
    rows = await session.execute(
        select(*digests).where(
            TufMetadataTable.role == TufRole.TARGETS.value, TufMetadataTable.version.in_(versions)
        )
    )
    return {
        target_key(path, digest)
        for row in rows
        for path, digest in zip((CATALOG_PATH, REVOCATIONS_PATH), row, strict=True)
    }


async def _list_uploaded(ctx: SigningContext) -> set[_Version]:
    keys = await ctx.storage.list_keys(Bucket.PUBLIC, METADATA_PREFIX)
    matches = [VERSIONED_METADATA.fullmatch(key) for key in keys]
    return {_Version(TufRole(item[2]), int(item[1])) for item in matches if item}


async def _sweep_expired(ctx: SigningContext, cutoff: datetime) -> None:
    """先删目录和吊销清单，再删指着它们的 targets：没删干净时下次还找得到。"""
    uploaded = await _list_uploaded(ctx)
    async with ctx.session_factory() as session:
        expired = uploaded & await _list_expired(session, cutoff)
        targets = {item.version for item in expired if item.role is TufRole.TARGETS}
        kept = {item.version for item in uploaded if item.role is TufRole.TARGETS} - targets
        documents: set[str] = set()
        if targets:
            documents = await _list_documents(session, targets)
            documents -= await _list_documents(session, kept)
    if await _delete_public(ctx, documents):
        await _delete_public(ctx, [metadata_key(item.role, item.version) for item in expired])


async def sweep_expired(ctx: SigningContext, now: datetime) -> None:
    cutoff = now - timedelta(days=ctx.settings.metadata_retention_days)
    try:
        await _sweep_expired(ctx, cutoff)
    except Exception:
        logger.warning("清理旧的元数据失败，下次再清", exc_info=True)
