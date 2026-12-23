"""签出新版本的在线元数据，存库、上传（docs/design/store-v1.md 5.1、5.4）。

timestamp 记着 snapshot 的版本和哈希，snapshot 记着 targets 的：前一个变了，后面的都要跟着变，所以
总是从某个角色起，往后的全部出新版本。timestamp.json 最后传：它上去之前，客户端看到的都是旧的一套。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from tuf.api.exceptions import UnsignedMetadataError
from tuf.api.metadata import Metadata, MetaFile, Root, Snapshot, TargetFile, Targets, Timestamp

from app.enums import TufRole
from app.storage import Bucket
from app.tuf.ceremony import online_key
from app.tuf.errors import SignerError
from app.tuf.layout import IMMUTABLE_CACHE, JSON_TYPE, TIMESTAMP_CACHE, metadata_key
from app.tuf.state import Chain, MetadataLock, SigningContext
from app.tuf.tables import TufMetadataTable
from app.tuf.transfers import run_each

logger = logging.getLogger(__name__)

HASH_ALGORITHM = "sha256"
TARGETS_FILE = "targets.json"
TARGETS_COMFORTABLE_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Issued:
    """签好的一个版本，body 是要上传的原样字节。"""

    role: TufRole
    version: int
    expires_at: datetime
    body: bytes

    def meta(self) -> MetaFile:
        return MetaFile.from_data(self.version, self.body, [HASH_ALGORITHM])


class Issuer:
    """签名要连 KMS，都是阻塞的，在线程里调。highest 是各角色用过的最大版本号。"""

    def __init__(
        self, ctx: SigningContext, root: Root, highest: Mapping[TufRole, int], now: datetime
    ) -> None:
        settings = ctx.settings
        self._signers = ctx.signers
        self._root = root
        self._highest = highest
        self._expires = {
            TufRole.TARGETS: now + timedelta(days=settings.tuf_targets_ttl_days),
            TufRole.SNAPSHOT: now + timedelta(days=settings.tuf_snapshot_ttl_days),
            TufRole.TIMESTAMP: now + timedelta(hours=settings.tuf_timestamp_ttl_hours),
        }

    def from_targets(self, files: Mapping[str, TargetFile]) -> list[Issued]:
        targets = self._issue(TufRole.TARGETS, Targets(targets=dict(files)))
        if len(targets.body) > TARGETS_COMFORTABLE_BYTES:
            logger.warning("targets 超过了 4 MiB，要改成按哈希分桶的布局（设计 5.1）")
        return [targets, *self._from_snapshot(targets.meta())]

    def renew(self, chain: Chain, first: TufRole) -> list[Issued]:
        """内容不变，first 和它后面的角色重签。

        已经公开、没记成上线的，recovery.py 先补过了。补不上的（timestamp.json 被删了、被换了）
        仍然可能有客户端见过，新的 timestamp 不能指回比它们旧的，所以有这种版本的角色也一起重签。
        """
        due = {first} | {
            role
            for role, metadata in chain.members()
            if self._highest.get(role, 0) > metadata.signed.version
        }
        if TufRole.TARGETS in due:
            return self.from_targets(chain.targets.signed.targets)
        if TufRole.SNAPSHOT in due:
            return self._from_snapshot(chain.snapshot.signed.meta[TARGETS_FILE])
        return [self._timestamp(chain.timestamp.signed.snapshot_meta)]

    def _from_snapshot(self, targets: MetaFile) -> list[Issued]:
        snapshot = self._issue(TufRole.SNAPSHOT, Snapshot(meta={TARGETS_FILE: targets}))
        return [snapshot, self._timestamp(snapshot.meta())]

    def _timestamp(self, snapshot: MetaFile) -> Issued:
        return self._issue(TufRole.TIMESTAMP, Timestamp(snapshot_meta=snapshot))

    def _issue[S: (Targets, Snapshot, Timestamp)](self, role: TufRole, signed: S) -> Issued:
        """签完马上用 root 验一遍：密钥中途被换掉时，坏的签名存不进库，也传不出去。"""
        signed.version = self._highest.get(role, 0) + 1
        signed.expires = self._expires[role]
        metadata = Metadata(signed)
        signer = self._signers.signer(role, online_key(self._root, role))
        try:
            metadata.sign(signer)
            self._root.verify_delegate(role.value, metadata.signed_bytes, metadata.signatures)
        except UnsignedMetadataError as exc:
            raise SignerError(f"{role.value} 没有签成：{exc}") from exc
        return Issued(role, signed.version, signed.expires, metadata.to_bytes())


async def store_and_upload(ctx: SigningContext, issued: Sequence[Issued], now: datetime) -> None:
    """先存库（published_at 为空），再传带版本号的文件。这时还没有 timestamp 指着它们。"""
    async with ctx.session_factory() as session, session.begin():
        session.add_all(
            TufMetadataTable(
                role=item.role.value,
                version=item.version,
                expires_at=item.expires_at,
                body=item.body,
                signed_at=now,
            )
            for item in issued
        )
    versioned = [item for item in issued if item.role is not TufRole.TIMESTAMP]
    await run_each(versioned, lambda item: _upload(ctx, item, IMMUTABLE_CACHE))


async def upload_timestamp(
    ctx: SigningContext, lock: MetadataLock, issued: Sequence[Issued]
) -> None:
    """传上去以后，客户端就能看到新的一套。传之前确认锁还在手里，免得盖掉别人更新的。"""
    await lock.ensure_held()
    timestamps = [item for item in issued if item.role is TufRole.TIMESTAMP]
    await run_each(timestamps, lambda item: _upload(ctx, item, TIMESTAMP_CACHE))


async def _upload(ctx: SigningContext, item: Issued, cache_control: str) -> None:
    await ctx.storage.put(
        Bucket.PUBLIC,
        metadata_key(item.role, item.version),
        item.body,
        content_type=JSON_TYPE,
        cache_control=cache_control,
    )


async def mark_published(session: AsyncSession, issued: Sequence[Issued], now: datetime) -> None:
    """已经记过上线的不动：锁中途丢了的话，别的进程可能已经替这一次补上了。"""
    table = TufMetadataTable
    keys = [(item.role.value, item.version) for item in issued]
    await session.execute(
        update(table)
        .where(tuple_(table.role, table.version).in_(keys), table.published_at.is_(None))
        .values(published_at=now)
    )
