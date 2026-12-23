"""通过、驳回、重新检查（docs/design/store-v1.md 4.5、4.7）。

要先认领才能下结论。通过以后等着签名上架，第一次通过的发布者不再算新发布者。
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.checker.records import delete_reports
from app.enums import ReviewDecision, VersionStatus
from app.errors import bad_request, conflict
from app.ids import utcnow
from app.jobs.queue import enqueue_check, enqueue_publish
from app.packages.access import VersionEntry
from app.packages.schemas import VersionBrief
from app.packages.tables import PackageTable, PackageVersionTable
from app.packages.views import load_brief
from app.packages.withdrawal import status_invalid
from app.packages.writes import AuditDraft, WriteContext
from app.publishers.tables import PublisherTable
from app.review.claims import claim_holder, claimed_by_other, lock_in_review, lock_version
from app.review.schemas import ApproveRequest, ChecklistItem, RejectRequest
from app.review.tables import ReviewTable

_RECHECKABLE = (VersionStatus.IN_REVIEW.value, VersionStatus.REJECTED.value)


async def _lock_publisher_of(session: AsyncSession, version_id: str) -> None:
    """通过时可能要改发布者，按约定的顺序先锁它，再锁版本。"""
    stmt = (
        select(PublisherTable.id)
        .join(PackageTable, PackageTable.publisher_id == PublisherTable.id)
        .join(PackageVersionTable, PackageVersionTable.package_id == PackageTable.id)
        .where(PackageVersionTable.id == version_id)
    )
    await session.execute(stmt.with_for_update(of=PublisherTable))


async def _lock_package_of(session: AsyncSession, version_id: str) -> None:
    """和上传排队：两边都可能让同一个版本号重新生效。"""
    stmt = (
        select(PackageTable.id)
        .join(PackageVersionTable, PackageVersionTable.package_id == PackageTable.id)
        .where(PackageVersionTable.id == version_id)
    )
    await session.execute(stmt.with_for_update(of=PackageTable))


async def _lock_claimed(ctx: WriteContext, version_id: str, draft: AuditDraft) -> VersionEntry:
    """锁住待审核的版本；要自己认领着才能下结论。"""
    entry = await lock_in_review(ctx.session, version_id, draft)
    holder = claim_holder(entry.version, utcnow())
    if holder is None:
        raise conflict("REVIEW_NOT_CLAIMED", "先认领，再审核")
    if holder != ctx.account.id:
        raise claimed_by_other()
    return entry


def _clear_claim(version: PackageVersionTable) -> None:
    version.claimed_by = None
    version.claimed_until = None


def _conclude(
    ctx: WriteContext,
    version: PackageVersionTable,
    decision: ReviewDecision,
    *,
    comment: str | None,
    checklist: Sequence[ChecklistItem] = (),
) -> None:
    approved = decision is ReviewDecision.APPROVE
    version.status = (VersionStatus.SIGNING if approved else VersionStatus.REJECTED).value
    _clear_claim(version)
    ctx.session.add(
        ReviewTable(
            version_id=version.id,
            reviewer_id=ctx.account.id,
            decision=decision.value,
            comment=comment,
            checklist=[item.value for item in checklist],
        )
    )


async def approve_version(ctx: WriteContext, version_id: str, body: ApproveRequest) -> VersionBrief:
    async with ctx.audited("version.approve", ("version", None)) as draft:
        await _lock_publisher_of(ctx.session, version_id)
        entry = await _lock_claimed(ctx, version_id, draft)
        if set(body.checklist) != set(ChecklistItem):
            raise bad_request("CHECKLIST_INCOMPLETE", "审核清单要逐项勾选")
        _conclude(
            ctx,
            entry.version,
            ReviewDecision.APPROVE,
            comment=body.comment,
            checklist=list(ChecklistItem),
        )
        if entry.publisher.first_approved_at is None:
            entry.publisher.first_approved_at = utcnow()
        await enqueue_publish(ctx.session)
    return await load_brief(ctx.session, entry.version)


async def reject_version(ctx: WriteContext, version_id: str, body: RejectRequest) -> VersionBrief:
    async with ctx.audited("version.reject", ("version", None)) as draft:
        entry = await _lock_claimed(ctx, version_id, draft)
        _conclude(ctx, entry.version, ReviewDecision.REJECT, comment=body.comment)
    return await load_brief(ctx.session, entry.version)


async def _is_replaced(session: AsyncSession, version: PackageVersionTable) -> bool:
    """驳回以后，同一个版本号又上传过。"""
    newer = select(PackageVersionTable.id).where(
        PackageVersionTable.package_id == version.package_id,
        PackageVersionTable.version == version.version,
        PackageVersionTable.id > version.id,
    )
    return await session.scalar(newer.limit(1)) is not None


async def _reset_inspection(session: AsyncSession, version: PackageVersionTable) -> None:
    """回到刚上传的样子：上次检查写下的东西，要等结构检查重新通过才算数。报告也删掉，跑着的时候不给人
    看旧的结论。
    """
    await delete_reports(session, [version.id])
    version.status = VersionStatus.CHECKING.value
    version.manifest = None
    version.risk = None
    version.permissions = None
    version.permissions_sha256 = None
    version.review_reasons = []
    _clear_claim(version)


async def recheck_version(ctx: WriteContext, version_id: str) -> VersionBrief:
    async with ctx.audited("version.recheck", ("version", None)) as draft:
        await _lock_package_of(ctx.session, version_id)
        version = (await lock_version(ctx.session, version_id, draft)).version
        if version.status not in _RECHECKABLE:
            raise status_invalid("待审核、未通过的版本才能重新检查")
        if claim_holder(version, utcnow()) not in (None, ctx.account.id):
            raise claimed_by_other()
        if await _is_replaced(ctx.session, version):
            raise conflict("VERSION_EXISTS", "这个版本号已经重新上传过")
        await _reset_inspection(ctx.session, version)
        await enqueue_check(ctx.session, version.id)
    return await load_brief(ctx.session, version)
