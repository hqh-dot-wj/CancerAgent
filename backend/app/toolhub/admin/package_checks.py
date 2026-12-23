"""能不能安装、升级到某个版本（docs/design/store-v1.md 7.2 第 2 步）。

页面上提前显示全部原因；安装、升级时按同样的顺序报第一个。依赖的库要问 executor，只在安装、升级时
查（PACKAGE_RUNTIME_UNAVAILABLE），不在这里。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from app.core.config import Settings
from app.core.utils import utcnow
from app.toolhub.admin.context import AdminContext
from app.toolhub.enums import InstallBlock, RiskLevel, StoreVersionStatus
from app.toolhub.package_errors import BLOCK_TITLES
from app.toolhub.packages.versions import PLATFORM_VERSION, is_newer
from app.toolhub.schemas.store import InstallBlockOut
from app.toolhub.store_tables import StorePackageVersionTable
from app.toolhub.tables import InstalledToolTable

__all__ = ["Candidate", "block_reasons", "index_stale", "install_blocks", "platform_mismatch"]


@dataclass(frozen=True, slots=True)
class Candidate:
    """要装的版本和它现在的处境。installed_version 为空表示没装过这个包。"""

    version: StorePackageVersionTable
    publisher: str | None  # 目录里已经没有这个包时为空
    index_expires_at: datetime | None  # 从没同步成功过时为空
    installed_version: str | None


def index_stale(expires_at: datetime | None, now: datetime) -> bool:
    """信任的元数据过期，或者从没同步成功过。"""
    return expires_at is None or expires_at <= now


def platform_mismatch(specifier: str) -> str | None:
    """清单的 platform 不包含当前平台时说明原因；写法不认识的按不包含算。"""
    try:
        supported = SpecifierSet(specifier).contains(PLATFORM_VERSION)
    except InvalidSpecifier:
        supported = False
    return None if supported else f"要求平台 {specifier}，当前是 {PLATFORM_VERSION}"


def _not_installable(candidate: Candidate, settings: Settings) -> str | None:
    status = candidate.version.status
    if status != StoreVersionStatus.PUBLISHED:
        revoked = status == StoreVersionStatus.REVOKED
        return "这个版本已被吊销" if revoked else "这个版本已撤回"
    allowed = settings.toolhub_store_publisher_set()
    if candidate.publisher is None or (allowed and candidate.publisher not in allowed):
        return "这个发布者不在允许安装的名单里"
    return None


def _too_new(candidate: Candidate, settings: Settings, now: datetime) -> str | None:
    """没有要求等的时候不看发布时间：仓库的时钟快一点，刚发布的版本就成了「将来」发布的。"""
    hours = settings.toolhub_store_min_age_hours
    if hours <= 0:
        return None
    published_at = candidate.version.published_at
    if published_at is None or published_at + timedelta(hours=hours) > now:
        return f"发布满 {hours} 小时才能安装"
    return None


def _already_installed(candidate: Candidate) -> bool:
    """装过的包只能升级到更高的版本。"""
    current = candidate.installed_version
    return current is not None and not is_newer(candidate.version.version, current)


def _reasons(
    candidate: Candidate, settings: Settings, now: datetime
) -> Iterator[tuple[InstallBlock, str]]:
    if index_stale(candidate.index_expires_at, now):
        yield InstallBlock.STORE_INDEX_STALE, BLOCK_TITLES[InstallBlock.STORE_INDEX_STALE]
    if (reason := _not_installable(candidate, settings)) is not None:
        yield InstallBlock.PACKAGE_NOT_INSTALLABLE, reason
    if (reason := _too_new(candidate, settings, now)) is not None:
        yield InstallBlock.PACKAGE_TOO_NEW, reason
    if _already_installed(candidate):
        reason = f"已安装 {candidate.installed_version}"
        yield InstallBlock.PACKAGE_ALREADY_INSTALLED, reason
    if (reason := platform_mismatch(candidate.version.platform or "")) is not None:
        yield InstallBlock.PACKAGE_INCOMPATIBLE, reason
    if candidate.version.risk == RiskLevel.L3:
        block = InstallBlock.PACKAGE_ISOLATION_UNAVAILABLE
        yield block, BLOCK_TITLES[block]


def block_reasons(candidate: Candidate, settings: Settings, now: datetime) -> list[InstallBlockOut]:
    return [
        InstallBlockOut(code=code, message=message)
        for code, message in _reasons(candidate, settings, now)
    ]


async def install_blocks(
    ctx: AdminContext, version: StorePackageVersionTable, installed: InstalledToolTable | None
) -> list[InstallBlockOut]:
    """installed 是装着这个包的工具：没装过时查能不能安装，装过时查能不能升级到这个版本。"""
    state = await ctx.stores.packages.get_sync_state()
    package = await ctx.stores.packages.get_store_package(version.package_id)
    candidate = Candidate(
        version=version,
        publisher=package.publisher_name if package is not None else None,
        index_expires_at=state.expires_at if state is not None else None,
        installed_version=installed.package_version if installed is not None else None,
    )
    return block_reasons(candidate, ctx.settings, utcnow())
