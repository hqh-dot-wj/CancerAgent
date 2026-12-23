"""数据库里要上目录、上吊销清单的版本，和发布以后改它们的状态（docs/design/store-v1.md 4.5、4.8）。

每次都按数据库的全部状态算，不只看变了的，所以重跑会收敛到同一个结果。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import VersionStatus
from app.packages.tables import PackageTable, PackageVersionTable
from app.publishers.tables import PublisherTable
from app.tuf.errors import TufError

logger = logging.getLogger(__name__)

# 上过架的，和等着上架的
TRACKED = (
    VersionStatus.SIGNING.value,
    VersionStatus.PUBLISHED.value,
    VersionStatus.WITHDRAWN.value,
    VersionStatus.REVOKED.value,
)


@dataclass(frozen=True, slots=True)
class Release:
    """一个版本。status 是现在的状态；target 是这次发布以后的，两个时间也是。"""

    version_id: str
    package_id: str
    package_type: str
    publisher_name: str
    publisher_display_name: str
    version: str
    status: VersionStatus
    target: VersionStatus
    sha256: str
    size: int
    object_key: str
    manifest: Mapping[str, Any]
    risk: str
    permissions: Mapping[str, Any]
    permissions_sha256: str
    published_at: datetime
    revoked_at: datetime
    revoked_reason: str
    revoked_note: str

    @property
    def label(self) -> str:
        return f"{self.package_id}@{self.version}"

    @property
    def is_revoked(self) -> bool:
        return self.target is VersionStatus.REVOKED

    @property
    def is_changed(self) -> bool:
        return self.status is not self.target


def settled_status(row: PackageVersionTable) -> VersionStatus:
    """发布以后的状态：等着撤回、恢复、吊销的按目标算，签名中的就是已发布。"""
    if row.pending_status is not None:
        return VersionStatus(row.pending_status)
    status = VersionStatus(row.status)
    return VersionStatus.PUBLISHED if status is VersionStatus.SIGNING else status


def _release(
    row: PackageVersionTable, package: PackageTable, publisher: PublisherTable, now: datetime
) -> Release:
    if row.manifest is None or row.risk is None:
        raise TufError(f"{package.id}@{row.version} 没有检查结果")  # 表的约束不许出现
    if row.permissions is None or row.permissions_sha256 is None:
        raise TufError(f"{package.id}@{row.version} 没有权限摘要")
    status = VersionStatus(row.status)
    was_revoked = status is VersionStatus.REVOKED
    return Release(
        version_id=row.id,
        package_id=package.id,
        package_type=package.type,
        publisher_name=publisher.name,
        publisher_display_name=publisher.display_name,
        version=row.version,
        status=status,
        target=settled_status(row),
        sha256=row.sha256,
        size=row.size,
        object_key=row.object_key,
        manifest=row.manifest,
        risk=row.risk,
        permissions=row.permissions,
        permissions_sha256=row.permissions_sha256,
        published_at=row.published_at or now,
        revoked_at=(row.revoked_at or row.updated_at) if was_revoked else now,
        revoked_reason=row.revoked_reason or "",
        revoked_note=row.revoked_note or "",
    )


async def load_releases(session: AsyncSession, now: datetime) -> list[Release]:
    """now 是这次发布的时间，写成新上架、新吊销的版本的时间。"""
    rows = await session.execute(
        select(PackageVersionTable, PackageTable, PublisherTable)
        .join(PackageTable, PackageTable.id == PackageVersionTable.package_id)
        .join(PublisherTable, PublisherTable.id == PackageTable.publisher_id)
        .where(PackageVersionTable.status.in_(TRACKED))
        .order_by(PackageVersionTable.id)
    )
    return [_release(row, package, publisher, now) for row, package, publisher in rows]


async def count_pending(session: AsyncSession) -> int:
    """等着发布的变动。"""
    stmt = select(func.count()).where(
        or_(
            PackageVersionTable.status == VersionStatus.SIGNING.value,
            PackageVersionTable.pending_status.is_not(None),
        )
    )
    return (await session.execute(stmt)).scalar_one()


def _settle(row: PackageVersionTable, release: Release, now: datetime) -> None:
    row.status = release.target.value
    if release.target is VersionStatus.REVOKED:
        row.revoked_at = now
    elif release.target is VersionStatus.WITHDRAWN:
        row.withdrawn_at = now
    elif release.status is VersionStatus.WITHDRAWN:  # 恢复：上架时间不变
        row.withdrawn_at = None
        row.withdrawn_by = None
    else:
        row.published_at = now
    # 发布的这段时间里又点了吊销：先落到刚发布的状态，吊销留给已经排上的下一个任务
    if row.pending_status == release.target.value:
        row.pending_status = None


async def settle_releases(
    session: AsyncSession, releases: Iterable[Release], now: datetime
) -> None:
    """元数据上线以后，把变了的版本改到新的状态。now 要和 load_releases 用同一个。

    状态和 load_releases 时不一样的不动：别的进程已经改过了，比如已经吊销的，不能再改回已发布。
    """
    changed = {item.version_id: item for item in releases if item.is_changed}
    rows = await session.scalars(
        select(PackageVersionTable)
        .where(PackageVersionTable.id.in_(list(changed)))
        .order_by(PackageVersionTable.id)
        .with_for_update()
    )
    for row in rows:
        release = changed[row.id]
        if row.status == release.status.value:
            _settle(row, release, now)
        else:
            logger.warning("%s 的状态已经变成 %s，不改", release.label, row.status)
