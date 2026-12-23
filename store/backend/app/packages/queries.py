"""包的列表、包详情、版本详情（docs/design/store-v1.md 4.5、4.9）。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Select, false, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, defer

from app.accounts.deps import CurrentAccount
from app.enums import PackageType, ReviewDecision, ReviewReason, RevokeReason, VersionStatus
from app.ids import utcnow
from app.packages.access import VersionLabel, find_package, find_version
from app.packages.schemas import (
    CheckReportOut,
    PackageDetail,
    PackageListItem,
    ReviewOut,
    RevocationOut,
    VersionDetail,
)
from app.packages.tables import CheckReportTable, PackageTable, PackageVersionTable
from app.packages.views import (
    account_ref,
    active_claim,
    load_names,
    package_ref,
    publisher_ref,
    version_brief,
)
from app.pagination import CursorPage, decode_time_cursor, keyset_after, make_page
from app.publishers.tables import PublisherTable
from app.review.tables import ReviewTable

type _ListRow = tuple[PackageTable, PublisherTable, PackageVersionTable | None]


@dataclass(frozen=True, slots=True)
class PackageFilter:
    """version_status 按最近一次上传的版本筛。"""

    q: str | None = None
    publisher: str | None = None
    package_type: PackageType | None = None
    version_status: VersionStatus | None = None


# 每个包最近一次上传的版本：跟着外层的包一行行取，一条语句查完
_latest = aliased(
    PackageVersionTable,
    select(PackageVersionTable)
    .where(PackageVersionTable.package_id == PackageTable.id)
    .order_by(PackageVersionTable.id.desc())
    .limit(1)
    .correlate(PackageTable)
    .lateral("latest"),
)


def _visible_to(account: CurrentAccount) -> ColumnElement[bool]:
    if account.is_staff:
        return true()
    if account.membership is None:
        return false()
    return PackageTable.publisher_id == account.membership.publisher_id


def _matching(account: CurrentAccount, wanted: PackageFilter) -> Select[str]:
    conditions = [_visible_to(account)]
    if wanted.q:
        in_id = PackageTable.id.icontains(wanted.q, autoescape=True)
        in_name = PackageTable.display_name.icontains(wanted.q, autoescape=True)
        conditions.append(or_(in_id, in_name))
    if wanted.publisher is not None:
        conditions.append(PublisherTable.name == wanted.publisher)
    if wanted.package_type is not None:
        conditions.append(PackageTable.type == wanted.package_type.value)
    if wanted.version_status is not None:
        conditions.append(_latest.status == wanted.version_status.value)
    return (
        select(PackageTable.id)
        .join(PublisherTable, PublisherTable.id == PackageTable.publisher_id)
        .outerjoin(_latest, true())
        .where(*conditions)
    )


def _list_item(row: _ListRow, names: Mapping[str, str]) -> PackageListItem:
    package, publisher, latest = row
    return PackageListItem(
        id=package.id,
        type=PackageType(package.type),
        display_name=package.display_name,
        summary=package.summary,
        publisher=publisher_ref(publisher),
        latest=version_brief(latest, names) if latest is not None else None,
        updated_at=package.updated_at,
    )


async def list_packages(
    session: AsyncSession,
    account: CurrentAccount,
    wanted: PackageFilter,
    *,
    cursor: str | None,
    limit: int,
) -> CursorPage[PackageListItem]:
    """最近有上传的在前。"""
    matching = _matching(account, wanted)
    total = await session.scalar(select(func.count()).select_from(matching.subquery()))
    stmt = (
        matching.with_only_columns(PackageTable, PublisherTable, _latest)
        .options(defer(_latest.manifest), defer(_latest.permissions))
        .order_by(PackageTable.updated_at.desc(), PackageTable.id.desc())
        .limit(limit + 1)
    )
    if cursor is not None:
        after = keyset_after((PackageTable.updated_at, PackageTable.id), decode_time_cursor(cursor))
        stmt = stmt.where(after)
    rows = (await session.execute(stmt)).all()
    names = await load_names(session, [row[2].uploaded_by for row in rows if row[2] is not None])
    return make_page(
        rows,
        limit,
        total or 0,
        cursor_of=lambda row: (row[0].updated_at.isoformat(), row[0].id),
        view=lambda row: _list_item(row, names),
    )


async def get_package(
    session: AsyncSession, account: CurrentAccount, package_id: str
) -> PackageDetail:
    entry = await find_package(session, account, package_id)
    package = entry.package
    latest_uploads = (
        select(func.max(PackageVersionTable.id))
        .where(PackageVersionTable.package_id == package_id)
        .group_by(PackageVersionTable.version)
    )
    stmt = (
        select(PackageVersionTable)
        .options(defer(PackageVersionTable.manifest), defer(PackageVersionTable.permissions))
        .where(PackageVersionTable.id.in_(latest_uploads))
        .order_by(PackageVersionTable.id.desc())
    )
    versions = (await session.scalars(stmt)).all()
    names = await load_names(session, [version.uploaded_by for version in versions])
    return PackageDetail(
        id=package.id,
        type=PackageType(package.type),
        display_name=package.display_name,
        summary=package.summary,
        publisher=publisher_ref(entry.publisher),
        created_at=package.created_at,
        versions=[version_brief(version, names) for version in versions],
    )


async def _load_reviews(session: AsyncSession, label: VersionLabel) -> Sequence[ReviewTable]:
    """这个版本号全部上传的审核，最近的在前。"""
    stmt = (
        select(ReviewTable)
        .join(PackageVersionTable, PackageVersionTable.id == ReviewTable.version_id)
        .where(
            PackageVersionTable.package_id == label.package_id,
            PackageVersionTable.version == label.version,
        )
        .order_by(ReviewTable.created_at.desc(), ReviewTable.id.desc())
    )
    return (await session.scalars(stmt)).all()


def _review_out(review: ReviewTable, names: Mapping[str, str]) -> ReviewOut:
    return ReviewOut(
        id=review.id,
        version_id=review.version_id,
        reviewer=account_ref(review.reviewer_id, names),
        decision=ReviewDecision(review.decision),
        comment=review.comment,
        checklist=review.checklist,
        created_at=review.created_at,
    )


def _revocation(version: PackageVersionTable, names: Mapping[str, str]) -> RevocationOut | None:
    if version.revoked_reason is None or version.revoked_by is None:
        return None
    return RevocationOut(
        reason=RevokeReason(version.revoked_reason),
        note=version.revoked_note,
        revoked_by=account_ref(version.revoked_by, names),
        revoked_at=version.revoked_at,
    )


async def get_version(
    session: AsyncSession, account: CurrentAccount, label: VersionLabel
) -> VersionDetail:
    entry = await find_version(session, account, label)
    version = entry.version
    reports = await session.scalars(
        select(CheckReportTable)
        .where(CheckReportTable.version_id == version.id)
        .order_by(CheckReportTable.position)
    )
    reviews = await _load_reviews(session, label)
    people = [version.uploaded_by, version.claimed_by, version.revoked_by]
    names = await load_names(session, [*people, *(review.reviewer_id for review in reviews)])
    return VersionDetail(
        **dict(version_brief(version, names)),
        package=package_ref(entry.package, entry.publisher),
        manifest=version.manifest,
        permissions=version.permissions,
        permissions_sha256=version.permissions_sha256,
        review_reasons=[ReviewReason(reason) for reason in version.review_reasons],
        checks=[CheckReportOut.model_validate(row, from_attributes=True) for row in reports],
        reviews=[_review_out(review, names) for review in reviews],
        claim=active_claim(version, names, utcnow()),
        withdrawn_at=version.withdrawn_at,
        revocation=_revocation(version, names),
    )
