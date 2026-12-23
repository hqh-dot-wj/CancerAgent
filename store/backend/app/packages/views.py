"""表里的行 → 接口的响应模型，包、版本、审核几处共用（docs/design/store-v1.md 4.9）。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.tables import StoreAccountTable
from app.enums import PackageType, RiskLevel, VersionStatus
from app.packages.schemas import ClaimOut, VersionBrief
from app.packages.tables import PackageTable, PackageVersionTable
from app.publishers.tables import PublisherTable
from app.schemas import AccountRef, PackageRef, PublisherRef


async def load_names(session: AsyncSession, account_ids: Iterable[str | None]) -> dict[str, str]:
    """账号 ID → 显示名，一次查完。已经删掉的账号不在里面。"""
    wanted = {account_id for account_id in account_ids if account_id is not None}
    if not wanted:
        return {}
    stmt = select(StoreAccountTable.id, StoreAccountTable.display_name).where(
        StoreAccountTable.id.in_(wanted)
    )
    rows = (await session.execute(stmt)).all()
    return {row.id: row.display_name for row in rows}


def account_ref(account_id: str, names: Mapping[str, str]) -> AccountRef:
    return AccountRef(id=account_id, display_name=names.get(account_id))


def publisher_ref(publisher: PublisherTable) -> PublisherRef:
    return PublisherRef(name=publisher.name, display_name=publisher.display_name)


def package_ref(package: PackageTable, publisher: PublisherTable) -> PackageRef:
    return PackageRef(
        id=package.id,
        type=PackageType(package.type),
        display_name=package.display_name,
        publisher=publisher_ref(publisher),
    )


def version_brief(version: PackageVersionTable, names: Mapping[str, str]) -> VersionBrief:
    pending = version.pending_status
    return VersionBrief(
        id=version.id,
        version=version.version,
        status=VersionStatus(version.status),
        pending_status=VersionStatus(pending) if pending is not None else None,
        risk=RiskLevel(version.risk) if version.risk is not None else None,
        size=version.size,
        sha256=version.sha256,
        uploaded_by=account_ref(version.uploaded_by, names),
        created_at=version.created_at,
        published_at=version.published_at,
    )


async def load_brief(session: AsyncSession, version: PackageVersionTable) -> VersionBrief:
    return version_brief(version, await load_names(session, [version.uploaded_by]))


def active_claim(
    version: PackageVersionTable, names: Mapping[str, str], now: datetime
) -> ClaimOut | None:
    """认领过期就等于没有认领。"""
    if version.claimed_by is None or version.claimed_until is None or version.claimed_until <= now:
        return None
    return ClaimOut(account=account_ref(version.claimed_by, names), until=version.claimed_until)
