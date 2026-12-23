"""吊销一个版本、一个包、一个发布者（docs/design/store-v1.md 4.8）。

- 上过架的、签名中的写 pending_status，等新的元数据发布出去才算吊销；等着撤回、恢复的直接盖掉。
- 吊销整个包、整个发布者时，还没走完流程的直接驳回，也留下审核记录：发布者看得到原因，以后重新检查时
  知道是人驳回的，固定要人工审核。已经驳回、吊销的不动。
- 先锁住发布者和包，上传、重新检查就插不进来；再锁住范围里的版本，审核、检查、签名也改不了它们的
  状态；然后按状态一次改完。
"""

from __future__ import annotations

import re

from sqlalchemy import ColumnElement, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.columns import NAME_MAX_LENGTH
from app.enums import ActiveStatus, ReviewDecision, VersionStatus
from app.errors import StoreError, not_found
from app.jobs.queue import enqueue_publish
from app.packages.access import VersionLabel, find_package, find_version
from app.packages.tables import PackageTable, PackageVersionTable
from app.packages.withdrawal import status_invalid
from app.packages.writes import AuditDraft, WriteContext
from app.publishers.tables import PublisherTable
from app.review.schemas import RevokeOut, RevokeRequest
from app.review.tables import ReviewTable

_PUBLISHER_NAME = re.compile(rf"[a-z0-9-]{{1,{NAME_MAX_LENGTH}}}")
_REVOCABLE = (
    VersionStatus.SIGNING.value,
    VersionStatus.PUBLISHED.value,
    VersionStatus.WITHDRAWN.value,
)
_UNFINISHED = (VersionStatus.CHECKING.value, VersionStatus.IN_REVIEW.value)


def _publisher_not_found() -> StoreError:
    return not_found("PUBLISHER_NOT_FOUND", "发布者不存在")


async def _lock_packages(session: AsyncSession, packages: ColumnElement[bool]) -> None:
    """锁住包，再锁住它们的版本。分成两条：等锁的时候别人提交的新版本，第二条才看得到。"""
    in_scope = select(PackageTable.id).where(packages)
    await session.execute(in_scope.order_by(PackageTable.id).with_for_update())
    versions = select(PackageVersionTable.id).where(PackageVersionTable.package_id.in_(in_scope))
    await session.execute(versions.order_by(PackageVersionTable.id).with_for_update())


async def _reject_unfinished(ctx: WriteContext, versions: ColumnElement[bool], comment: str) -> int:
    """还在检查、审核的直接驳回，返回几个。"""
    version = PackageVersionTable
    rejected = await ctx.session.scalars(
        update(version)
        .where(versions, version.status.in_(_UNFINISHED))
        .values(status=VersionStatus.REJECTED.value, claimed_by=None, claimed_until=None)
        .returning(version.id)
    )
    reviews = [
        ReviewTable(
            version_id=version_id,
            reviewer_id=ctx.account.id,
            decision=ReviewDecision.REJECT.value,
            comment=comment,
        )
        for version_id in rejected
    ]
    ctx.session.add_all(reviews)
    return len(reviews)


async def _revoke(
    ctx: WriteContext, versions: ColumnElement[bool], body: RevokeRequest, draft: AuditDraft
) -> RevokeOut:
    """versions 是范围，里面的行已经锁住。"""
    version = PackageVersionTable
    rejected = await _reject_unfinished(ctx, versions, body.note)
    revoked = await ctx.session.scalars(
        update(version)
        .where(versions, version.status.in_(_REVOCABLE))
        .values(
            pending_status=VersionStatus.REVOKED.value,
            revoked_by=ctx.account.id,
            revoked_reason=body.reason.value,
            revoked_note=body.note,
        )
        .returning(version.id)
    )
    count = len(revoked.all())
    draft.summary |= {
        "reason": body.reason.value,
        "note": body.note,
        "versions": count,
        "rejected": rejected,
    }
    if count:
        await enqueue_publish(ctx.session, urgent=True)
    return RevokeOut(versions=count, rejected=rejected)


async def revoke_version(ctx: WriteContext, label: VersionLabel, body: RevokeRequest) -> RevokeOut:
    async with ctx.audited("version.revoke", ("version", str(label))) as draft:
        version = (await find_version(ctx.session, ctx.account, label, lock=True)).version
        if version.status not in _REVOCABLE:
            raise status_invalid("签名中、已发布、已撤回的版本才能吊销")
        return await _revoke(ctx, PackageVersionTable.id == version.id, body, draft)


async def revoke_package(ctx: WriteContext, package_id: str, body: RevokeRequest) -> RevokeOut:
    async with ctx.audited("package.revoke", ("package", package_id)) as draft:
        await find_package(ctx.session, ctx.account, package_id)
        await _lock_packages(ctx.session, PackageTable.id == package_id)
        return await _revoke(ctx, PackageVersionTable.package_id == package_id, body, draft)


async def revoke_publisher(ctx: WriteContext, name: str, body: RevokeRequest) -> RevokeOut:
    """同时停用这个发布者。"""
    if _PUBLISHER_NAME.fullmatch(name) is None:
        raise _publisher_not_found()
    async with ctx.audited("publisher.revoke", ("publisher", None)) as draft:
        found = select(PublisherTable).where(PublisherTable.name == name)
        publisher = await ctx.session.scalar(found.with_for_update())
        if publisher is None:
            raise _publisher_not_found()
        draft.target = ("publisher", publisher.id)
        publisher.status = ActiveStatus.DISABLED.value
        owned = PackageTable.publisher_id == publisher.id
        await _lock_packages(ctx.session, owned)
        packages = select(PackageTable.id).where(owned)
        return await _revoke(ctx, PackageVersionTable.package_id.in_(packages), body, draft)
