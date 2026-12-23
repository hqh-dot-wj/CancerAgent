"""到期前重签（docs/design/store-v1.md 5.1、5.4）。

只重签上线着的内容，不看数据库里有没有新的变动：某个版本发布不了，也不能让 timestamp 过期。
上线着的以公开桶为准：上一次发布已经公开、没来得及记成上线的，先补上再签。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from app.audit import SYSTEM_ACTOR, AuditEvent, record
from app.enums import TufRole
from app.jobs.queue import enqueue_publish
from app.tuf.cleanup import sweep_expired, sweep_revoked
from app.tuf.issuing import Issuer, mark_published, store_and_upload, upload_timestamp
from app.tuf.recovery import catch_up
from app.tuf.releases import count_pending
from app.tuf.state import Chain, MetadataLock, SigningContext, SigningState, load_state

logger = logging.getLogger(__name__)

TARGETS_RENEW_BEFORE = timedelta(days=7)
SNAPSHOT_RENEW_BEFORE = timedelta(days=2)
ROOT_RENEW_BEFORE = timedelta(days=60)


def first_due(chain: Chain, now: datetime) -> TufRole:
    """从哪个角色开始重签。timestamp 每次都重签。"""
    if chain.targets.signed.expires - now <= TARGETS_RENEW_BEFORE:
        return TufRole.TARGETS
    if chain.snapshot.signed.expires - now <= SNAPSHOT_RENEW_BEFORE:
        return TufRole.SNAPSHOT
    return TufRole.TIMESTAMP


async def _renew(
    ctx: SigningContext, lock: MetadataLock, state: SigningState, chain: Chain
) -> None:
    now = ctx.now()
    issuer = Issuer(ctx, state.root.signed, state.highest, now)
    issued = await asyncio.to_thread(issuer.renew, chain, first_due(chain, now))
    await store_and_upload(ctx, issued, now)
    await upload_timestamp(ctx, lock, issued)
    versions = {item.role.value: item.version for item in issued}
    async with ctx.session_factory() as session, session.begin():
        await mark_published(session, issued, now)
        record(session, AuditEvent("signing.resign", SYSTEM_ACTOR, ("tuf", None), versions))
    await sweep_revoked(ctx)
    await sweep_expired(ctx, now)


async def resign_metadata(ctx: SigningContext, lock: MetadataLock) -> None:
    async with ctx.session_factory() as session:
        state = await load_state(session)
    state = await catch_up(ctx, lock, state)
    if state.root.signed.expires - ctx.now() <= ROOT_RENEW_BEFORE:
        logger.warning("root 在 %s 过期，要开仪式续期", state.root.signed.expires)
    if state.chain is not None:
        await _renew(ctx, lock, state, state.chain)
    async with ctx.session_factory() as session, session.begin():
        # 发布重试到上限就停了，每次重签时再排一个；第一次发布也一样。还排着的不从头数：一直失败的
        # 要能走到最后一次，记下审计
        if state.chain is None or await count_pending(session):
            await enqueue_publish(session, renew=False)
