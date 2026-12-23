"""找包和版本：谁看得到，写之前怎么锁（docs/design/store-v1.md 4.2、4.5）。

- 仓库人员都看得到；发布者只看得到自己的包，别人的和不存在的一样 404。
- 一个版本号对应最近一次上传：被驳回的版本号可以重新上传，按 id 倒序取第一条。
- 锁的顺序是命名空间 → 发布者 → 包 → 版本，几个包一起锁时按 ID 排。都按这个顺序，就不会互相等死。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.deps import CurrentAccount
from app.enums import VersionStatus
from app.errors import StoreError, not_found
from app.packages.tables import PackageTable, PackageVersionTable
from app.packages.versions import highest_below
from app.publishers.tables import PublisherTable

# 只挡住不可能存在的写法（太长、有控制字符），免得拿去查库、写审计时出错；清单的规则在 rules/
_PACKAGE_ID = re.compile(r"[a-z0-9.-]{1,100}/[a-z0-9-]{1,64}")
_VERSION = re.compile(r"[0-9A-Za-z.-]{1,64}")
_BASE_STATUSES = (VersionStatus.PUBLISHED.value, VersionStatus.WITHDRAWN.value)


@dataclass(frozen=True, slots=True)
class VersionLabel:
    """包的一个版本号；写成「包 ID@版本」就是审计的目标。"""

    package_id: str
    version: str

    def __str__(self) -> str:
        return f"{self.package_id}@{self.version}"


@dataclass(frozen=True, slots=True)
class PackageEntry:
    package: PackageTable
    publisher: PublisherTable


@dataclass(frozen=True, slots=True)
class VersionEntry:
    version: PackageVersionTable
    package: PackageTable
    publisher: PublisherTable

    @property
    def label(self) -> VersionLabel:
        return VersionLabel(self.version.package_id, self.version.version)


def package_not_found() -> StoreError:
    return not_found("PACKAGE_NOT_FOUND", "包不存在")


def version_not_found() -> StoreError:
    return not_found("VERSION_NOT_FOUND", "版本不存在")


def package_id_of(namespace: str, name: str) -> str:
    """路径上的两段拼成包 ID。"""
    package_id = f"{namespace}/{name}"
    if _PACKAGE_ID.fullmatch(package_id) is None:
        raise package_not_found()
    return package_id


def version_label_of(namespace: str, name: str, version: str) -> VersionLabel:
    package_id = package_id_of(namespace, name)
    if _VERSION.fullmatch(version) is None:
        raise version_not_found()
    return VersionLabel(package_id, version)


async def find_package(
    session: AsyncSession, account: CurrentAccount, package_id: str
) -> PackageEntry:
    stmt = (
        select(PackageTable, PublisherTable)
        .join(PublisherTable, PublisherTable.id == PackageTable.publisher_id)
        .where(PackageTable.id == package_id)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise package_not_found()
    package, publisher = row
    if not (account.is_staff or account.is_member_of(publisher.id)):
        raise package_not_found()
    return PackageEntry(package, publisher)


async def find_version(
    session: AsyncSession, account: CurrentAccount, label: VersionLabel, *, lock: bool = False
) -> VersionEntry:
    """lock 为真时锁住版本的行，改它的状态之前用。"""
    entry = await find_package(session, account, label.package_id)
    stmt = (
        select(PackageVersionTable)
        .where(
            PackageVersionTable.package_id == label.package_id,
            PackageVersionTable.version == label.version,
        )
        .order_by(PackageVersionTable.id.desc())
        .limit(1)
    )
    version = await session.scalar(stmt.with_for_update() if lock else stmt)
    if version is None:
        raise version_not_found()
    return VersionEntry(version, entry.package, entry.publisher)


async def find_base_version(
    session: AsyncSession, label: VersionLabel
) -> PackageVersionTable | None:
    """上一个已发布版本：版本号更低的、已发布或已撤回的里面最高的。权限和文件的差异都和它比。"""
    published = (
        PackageVersionTable.package_id == label.package_id,
        PackageVersionTable.status.in_(_BASE_STATUSES),
    )
    numbers = await session.scalars(select(PackageVersionTable.version).where(*published))
    base = highest_below(label.version, numbers)
    if base is None:
        return None
    stmt = select(PackageVersionTable).where(*published, PackageVersionTable.version == base)
    return await session.scalar(stmt)
