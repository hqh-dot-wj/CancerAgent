"""审核队列与认领（docs/design/store-v1.md 4.7）。

认领记在版本上，过期就等于没有认领：别人可以接着认领，自己也要重新认领才能审。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.enums import ReviewReason, RiskLevel, VersionStatus
from app.errors import StoreError, conflict
from app.ids import utcnow
from app.packages.access import VersionEntry, version_not_found
from app.packages.tables import PackageTable, PackageVersionTable
from app.packages.views import active_claim, load_names, package_ref
from app.packages.writes import AuditDraft, WriteContext
from app.pagination import CursorPage, decode_time_cursor, keyset_after, make_page
from app.publishers.tables import PublisherTable
from app.review.schemas import ReviewQueueItem

_VERSION_ID = re.compile(r"ver_[0-9a-f]{32}")
_ENTRIES = (
    select(PackageVersionTable, PackageTable, PublisherTable)
    .join(PackageTable, PackageTable.id == PackageVersionTable.package_id)
    .join(PublisherTable, PublisherTable.id == PackageTable.publisher_id)
)


def claimed_by_other() -> StoreError:
    return conflict("REVIEW_CLAIMED", "别人正在审核这个版本")


def claim_holder(version: PackageVersionTable, now: datetime) -> str | None:
    """正在审的人；没人认领，或者认领过期时为空。"""
    if version.claimed_until is None or version.claimed_until <= now:
        return None
    return version.claimed_by


async def lock_version(session: AsyncSession, version_id: str, draft: AuditDraft) -> VersionEntry:
    """按版本 ID 找到版本，锁住它的行，并把审计的目标补上。"""
    if _VERSION_ID.fullmatch(version_id) is None:
        raise version_not_found()
    stmt = _ENTRIES.where(PackageVersionTable.id == version_id)
    row = (await session.execute(stmt.with_for_update(of=PackageVersionTable))).one_or_none()
    if row is None:
        raise version_not_found()
    entry = VersionEntry(*row)
    draft.target = ("version", str(entry.label))
    return entry


async def lock_in_review(session: AsyncSession, version_id: str, draft: AuditDraft) -> VersionEntry:
    entry = await lock_version(session, version_id, draft)
    if entry.version.status != VersionStatus.IN_REVIEW.value:
        raise conflict("VERSION_NOT_IN_REVIEW", "这个版本不在待审核")
    return entry


def _queue_item(entry: VersionEntry, names: Mapping[str, str], now: datetime) -> ReviewQueueItem:
    version = entry.version
    return ReviewQueueItem(
        version_id=version.id,
        version=version.version,
        package=package_ref(entry.package, entry.publisher),
        # 数据库约束保证待审核的版本有等级
        risk=RiskLevel(cast(str, version.risk)),
        reasons=[ReviewReason(reason) for reason in version.review_reasons],
        uploaded_at=version.created_at,
        claim=active_claim(version, names, now),
    )


async def list_queue(
    session: AsyncSession, *, cursor: str | None, limit: int
) -> CursorPage[ReviewQueueItem]:
    """先上传的在前。别人认领了的也列，能看到是谁在审。"""
    version = PackageVersionTable
    waiting = version.status == VersionStatus.IN_REVIEW.value
    total = await session.scalar(select(func.count()).select_from(version).where(waiting))
    stmt = (
        _ENTRIES.options(defer(version.manifest), defer(version.permissions))
        .where(waiting)
        .order_by(version.created_at, version.id)
        .limit(limit + 1)
    )
    if cursor is not None:
        columns = (version.created_at, version.id)
        stmt = stmt.where(keyset_after(columns, decode_time_cursor(cursor), descending=False))
    rows = (await session.execute(stmt)).all()
    entries = [VersionEntry(*row) for row in rows]
    names = await load_names(session, [entry.version.claimed_by for entry in entries])
    now = utcnow()
    return make_page(
        entries,
        limit,
        total or 0,
        cursor_of=lambda entry: (entry.version.created_at.isoformat(), entry.version.id),
        view=lambda entry: _queue_item(entry, names, now),
    )


async def claim_version(ctx: WriteContext, version_id: str, *, minutes: int) -> ReviewQueueItem:
    """自己已经认领的，重新计时。"""
    async with ctx.audited("version.claim", ("version", None)) as draft:
        entry = await lock_in_review(ctx.session, version_id, draft)
        now = utcnow()
        if claim_holder(entry.version, now) not in (None, ctx.account.id):
            raise claimed_by_other()
        entry.version.claimed_by = ctx.account.id
        entry.version.claimed_until = now + timedelta(minutes=minutes)
    return _queue_item(entry, {ctx.account.id: ctx.account.display_name}, now)
