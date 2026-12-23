"""发布签好的 root（docs/design/store-v1.md 5.5）。

在 store-worker 的环境里跑：要数据库、公开桶和在线签名器。换了在线密钥时，新的 root 一上去，客户端
就不认旧密钥签的元数据了，所以先把重签的都准备好，再接连上传 root 和 timestamp.json。

root 上传成功以后才记进库里。中途失败时用同一份文件再跑一次，会接着做完。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from tuf.api.exceptions import RepositoryError
from tuf.api.metadata import Metadata, Root

from app.audit import SYSTEM_ACTOR, AuditEvent, record
from app.enums import TufRole
from app.jobs.queue import enqueue_publish
from app.storage import Bucket, ObjectMissingError
from app.tuf.ceremony import ONLINE_ROLES, online_key, review_root
from app.tuf.errors import RootRejectedError, RootUnfinishedError
from app.tuf.issuing import Issued, Issuer, mark_published, store_and_upload, upload_timestamp
from app.tuf.layout import IMMUTABLE_CACHE, JSON_TYPE, metadata_key
from app.tuf.recovery import catch_up
from app.tuf.state import (
    Chain,
    MetadataLock,
    SigningContext,
    SigningState,
    find_state,
    metadata_lock,
    trusts,
)
from app.tuf.tables import TufMetadataTable


@dataclass(frozen=True, slots=True)
class RootResult:
    """resigned 是跟着重签的在线角色；is_new 为假时这份 root 早就发布过了。"""

    version: int
    resigned: tuple[TufRole, ...]
    is_new: bool


async def _refuse_fork(ctx: SigningContext, draft: Metadata[Root]) -> None:
    """公开桶里已经有同一版本的另一份时拒绝：有的客户端可能信任了它，再换一份就接不上了。"""
    try:
        existing = await ctx.storage.get(
            Bucket.PUBLIC, metadata_key(TufRole.ROOT, draft.signed.version)
        )
    except ObjectMissingError:
        return
    try:
        same = Metadata[Root].from_bytes(existing).signed_bytes == draft.signed_bytes
    except RepositoryError:
        same = False
    if not same:
        raise RootRejectedError(f"公开桶里已经有另一份版本 {draft.signed.version} 的 root")


def _check_signers(ctx: SigningContext, root: Root) -> None:
    """配置的在线签名器和新 root 对不上时，在上传之前就报错。"""
    for role in ONLINE_ROLES:
        ctx.signers.signer(role, online_key(root, role))


async def _settle_previous(
    ctx: SigningContext, lock: MetadataLock, state: SigningState
) -> SigningState:
    """上一次发布已经公开、没记成上线的先补上，再从它重签。

    公开着的已经是新密钥签的，就是这一份 root 上次停在了最后一步（换一份的话，前面已经拒绝了）。
    上次重签的内容和库里记着的一样，照记着的再签一遍就行。
    """
    try:
        return await catch_up(ctx, lock, state)
    except RootUnfinishedError:
        return state


def _first_untrusted(root: Root, chain: Chain) -> TufRole | None:
    """换了密钥的第一个角色，从它开始重签。"""
    changed = [role for role, metadata in chain.members() if not trusts(root, role, metadata)]
    return changed[0] if changed else None


async def _resign(
    ctx: SigningContext, root: Root, state: SigningState | None, now: datetime
) -> list[Issued]:
    if state is None or state.chain is None:
        return []
    first = _first_untrusted(root, state.chain)
    if first is None:
        return []
    issuer = Issuer(ctx, root, state.highest, now)
    return await asyncio.to_thread(issuer.renew, state.chain, first)


async def _record(
    ctx: SigningContext, draft: Metadata[Root], issued: Sequence[Issued], now: datetime
) -> None:
    root = draft.signed
    resigned = [item.role.value for item in issued]
    summary = {"version": root.version, "expires_at": root.expires.isoformat()}
    async with ctx.session_factory() as session, session.begin():
        session.add(
            TufMetadataTable(
                role=TufRole.ROOT.value,
                version=root.version,
                expires_at=root.expires,
                body=draft.to_bytes(),
                signed_at=now,
                published_at=now,
            )
        )
        await mark_published(session, issued, now)
        event = AuditEvent(
            "signing.root",
            SYSTEM_ACTOR,
            ("tuf", TufRole.ROOT.value),
            summary | {"resigned": resigned},
        )
        record(session, event)
        # 第一次发布要靠它建出三个在线角色；已经有了的，跑一遍也不会出新版本
        await enqueue_publish(session)


async def publish_root(ctx: SigningContext, draft: Metadata[Root]) -> RootResult:
    version = draft.signed.version
    async with metadata_lock(ctx.session_factory) as lock:
        now = ctx.now()
        async with ctx.session_factory() as session:
            state = await find_state(session)
        if state is not None and state.root.signed_bytes == draft.signed_bytes:
            return RootResult(version, (), is_new=False)
        review_root(draft, state.root.signed if state else None, now=now)
        await _refuse_fork(ctx, draft)
        await asyncio.to_thread(_check_signers, ctx, draft.signed)
        if state is not None:
            state = await _settle_previous(ctx, lock, state)
        issued = await _resign(ctx, draft.signed, state, now)
        await store_and_upload(ctx, issued, now)
        await lock.ensure_held()
        await ctx.storage.put(
            Bucket.PUBLIC,
            metadata_key(TufRole.ROOT, version),
            draft.to_bytes(),
            content_type=JSON_TYPE,
            cache_control=IMMUTABLE_CACHE,
        )
        await upload_timestamp(ctx, lock, issued)
        await _record(ctx, draft, issued, now)
    return RootResult(version, tuple(item.role for item in issued), is_new=True)
