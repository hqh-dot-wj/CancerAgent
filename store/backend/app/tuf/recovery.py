"""接上中断的发布（docs/design/store-v1.md 5.4）。

timestamp.json 传上去了，进程却在记成上线之前停了：客户端看到的已经是新的一套，库里记着的还是旧的。
这时照记着的重签，刚公开的吊销就会从清单里消失，版本也会回到目录里。所以出新版本之前先看公开桶里的
timestamp.json 是哪一套：是还没记的，就先记成上线、补上版本的状态，再从它接着签。

逐字节比对，只认库里自己签过的；比记着的还旧的不认。对不上时照记着的来，等着发布的变动还在库里，
后面的发布会重新带上。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession
from tuf.api.exceptions import RepositoryError
from tuf.api.metadata import Metadata, MetaFile, Snapshot, TargetFile, Targets, Timestamp

from app.enums import TufRole, VersionStatus
from app.storage import Bucket, ObjectMissingError
from app.tuf.errors import MetadataCorruptError, RootUnfinishedError
from app.tuf.issuing import TARGETS_FILE, Issued
from app.tuf.layout import REVOCATIONS_PATH, TIMESTAMP_KEY
from app.tuf.listing import find_artifact, read_document
from app.tuf.releases import Release, load_releases
from app.tuf.settling import settle
from app.tuf.state import Chain, MetadataLock, SigningContext, SigningState, load_state, trusts
from app.tuf.tables import TufMetadataTable

logger = logging.getLogger(__name__)

# (包 ID, 版本号) → 制品的 sha256
type Revoked = Mapping[tuple[str, str], str]


@dataclass(frozen=True, slots=True)
class _Online:
    """公开桶里正在用的一套。unrecorded 是里面还没记成上线的，signed_at 是它们签出来的时间。"""

    chain: Chain
    unrecorded: Sequence[Issued]
    signed_at: datetime


async def _find_timestamp(
    ctx: SigningContext, session: AsyncSession, recorded: int
) -> TufMetadataTable | None:
    """公开桶里的 timestamp.json 是库里的哪一行。就是记着的那一版，或者对不上时为空。"""
    try:
        body = await ctx.storage.get(Bucket.PUBLIC, TIMESTAMP_KEY)
    except ObjectMissingError:
        return None
    table = TufMetadataTable
    row = await session.scalar(
        select(table).where(
            table.role == TufRole.TIMESTAMP.value, table.version >= recorded, table.body == body
        )
    )
    if row is None:
        logger.warning("公开桶里的 timestamp.json 和最近签过的都对不上，照记着的那一版接着签")
        return None
    return row if row.published_at is None else None


def _open_targets(meta: MetaFile, body: bytes) -> Metadata[Targets]:
    meta.verify_length_and_hashes(body)
    return Metadata[Targets].from_bytes(body)


async def _load_chain(
    session: AsyncSession, timestamp_row: TufMetadataTable
) -> tuple[Chain, list[TufMetadataTable]]:
    """从 timestamp 顺着找到 snapshot 和 targets，版本、哈希都要对得上。"""
    table = TufMetadataTable
    timestamp = Metadata[Timestamp].from_bytes(timestamp_row.body)
    meta = timestamp.signed.snapshot_meta
    snapshot_row = await session.get_one(table, (TufRole.SNAPSHOT.value, meta.version))
    meta.verify_length_and_hashes(snapshot_row.body)
    snapshot = Metadata[Snapshot].from_bytes(snapshot_row.body)
    meta = snapshot.signed.meta[TARGETS_FILE]
    targets_row = await session.get_one(table, (TufRole.TARGETS.value, meta.version))
    targets = await asyncio.to_thread(_open_targets, meta, targets_row.body)
    return Chain(targets, snapshot, timestamp), [targets_row, snapshot_row, timestamp_row]


async def _find_online(ctx: SigningContext, state: SigningState) -> _Online | None:
    """公开着的一套还没记成上线时返回它。平时一条没记的都没有，不用去读公开桶。"""
    recorded = state.chain.timestamp.signed.version if state.chain is not None else 0
    if state.highest.get(TufRole.TIMESTAMP, 0) <= recorded:
        return None
    async with ctx.session_factory() as session:
        found = await _find_timestamp(ctx, session, recorded)
        if found is None:
            return None
        try:
            chain, rows = await _load_chain(session, found)
        except (RepositoryError, NoResultFound) as exc:
            raise MetadataCorruptError("库里没记成上线的元数据互相对不上") from exc
    unrecorded = [
        Issued(TufRole(row.role), row.version, row.expires_at, row.body)
        for row in rows
        if row.published_at is None
    ]
    return _Online(chain, unrecorded, found.signed_at)


async def _load_revoked(ctx: SigningContext, listed: Mapping[str, TargetFile]) -> Revoked:
    """公开着的吊销清单。读不出来时为空：等着吊销的先不动，下一次发布会重新生成清单。"""
    document = await read_document(ctx, listed, REVOCATIONS_PATH)
    entries = json.loads(document)["revocations"] if document is not None else []
    return {(entry["package"], entry["version"]): entry["sha256"] for entry in entries}


def _online_status(
    release: Release, listed: Mapping[str, TargetFile], revoked: Revoked
) -> VersionStatus:
    """这个版本在公开着的一套里是什么状态。里面没有它，或者说不准的，还是现在的状态。"""
    if release.status is VersionStatus.REVOKED:
        return release.status
    entry = find_artifact(listed, release)
    if entry is not None:
        return VersionStatus(entry.unrecognized_fields["custom"]["status"])
    is_revoked = revoked.get((release.package_id, release.version)) == release.sha256
    return VersionStatus.REVOKED if is_revoked and release.is_revoked else release.status


async def _record(ctx: SigningContext, lock: MetadataLock, online: _Online) -> None:
    listed = online.chain.targets.signed.targets
    revoked = await _load_revoked(ctx, listed)
    async with ctx.session_factory() as session:
        releases = await load_releases(session, online.signed_at)
    settled = [replace(item, target=_online_status(item, listed, revoked)) for item in releases]
    await settle(ctx, lock, online.unrecorded, settled, at=online.signed_at, recovered=True)


def _is_trusted(state: SigningState, chain: Chain) -> bool:
    return all(trusts(state.root.signed, role, item) for role, item in chain.members())


async def catch_up(ctx: SigningContext, lock: MetadataLock, state: SigningState) -> SigningState:
    """公开着的一套还没记成上线时补上，返回现在的状态。

    那一套不是现在的 root 认的密钥签的，说明换密钥的 root publish 停在了最后一步，要抛
    RootUnfinishedError：客户端已经换到新 root，拿旧密钥接着签，反而都不认了。
    """
    online = await _find_online(ctx, state)
    if online is None:
        return state
    if not await asyncio.to_thread(_is_trusted, state, online.chain):
        raise RootUnfinishedError
    logger.warning("上一次发布没来得及记成上线，先补上")
    await _record(ctx, lock, online)
    async with ctx.session_factory() as session:
        return await load_state(session)
