"""仓库目录和同步状态转成响应（docs/design/store-v1.md 6.4、7.7）。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from app.toolhub.admin.package_checks import index_stale
from app.toolhub.admin.package_permissions import permissions_out
from app.toolhub.enums import StoreVersionStatus
from app.toolhub.packages.versions import is_newer, is_prerelease, newest_first
from app.toolhub.repo.store_catalog import RevokedInstall
from app.toolhub.schemas.package_permissions import PermissionDiffOut
from app.toolhub.schemas.store import (
    InstallBlockOut,
    StoreInstalledOut,
    StorePackageItem,
    StorePackageOut,
    StorePublisherOut,
    StoreRevocationOut,
    StoreStatusOut,
    StoreSyncHealth,
    StoreVersionItem,
    StoreVersionOut,
)
from app.toolhub.store_tables import (
    StorePackageTable,
    StorePackageVersionTable,
    StoreSyncStateTable,
)
from app.toolhub.tables import InstalledToolTable

__all__ = ["package_item", "package_out", "status_out", "sync_health", "version_out"]


def sync_health(state: StoreSyncStateTable | None, now: datetime) -> StoreSyncHealth:
    """expires_at 为空：还没同步成功过，或者刚重置过信任。过期比失败要紧，先判断过期。"""
    if state is None or state.last_success_at is None or state.expires_at is None:
        return StoreSyncHealth.NEVER
    if index_stale(state.expires_at, now):
        return StoreSyncHealth.EXPIRED
    return StoreSyncHealth.OK if state.last_error_code is None else StoreSyncHealth.FAILED


def _revocation_out(item: RevokedInstall) -> StoreRevocationOut:
    row = item.revoked
    return StoreRevocationOut.model_validate(
        {
            "reason": row.revoked_reason,
            "note": row.revoked_note or None,
            "revoked_at": row.revoked_at,
            "tool_id": item.tool.id,
            "tool_name": item.tool.name,
            "version": row.version,
            "current": row.version == item.tool.package_version,
        }
    )


def status_out(
    state: StoreSyncStateTable | None,
    revoked: Sequence[RevokedInstall],
    *,
    syncing: bool,
    web_url: str | None,
    now: datetime,
) -> StoreStatusOut:
    row = state or StoreSyncStateTable()
    return StoreStatusOut.model_validate(
        {
            "health": sync_health(state, now),
            "syncing": syncing,
            "last_attempt_at": row.last_attempt_at,
            "last_success_at": row.last_success_at,
            "expires_at": row.expires_at,
            "last_error_code": row.last_error_code,
            "last_error_message": row.last_error_message,
            "recent_revocations": [_revocation_out(item) for item in revoked],
            "web_url": web_url,
        }
    )


def package_item(
    package: StorePackageTable,
    latest: StorePackageVersionTable | None,
    tool: InstalledToolTable | None,
) -> StorePackageItem:
    """latest 是最新的正式版，只有预发布版的包没有；tool 是装着这个包的工具。"""
    installed = None
    if tool is not None and tool.package_version is not None:
        installed = StoreInstalledOut(tool_id=tool.id, version=tool.package_version)
    return StorePackageItem.model_validate(
        {
            "id": package.id,
            "type": package.type,
            "display_name": package.display_name,
            "summary": package.summary,
            "publisher": StorePublisherOut(
                name=package.publisher_name, display_name=package.publisher_display_name
            ),
            "latest_version": latest.version if latest else None,
            "risk": latest.risk if latest else None,
            "updated_at": package.updated_at,
            "has_icon": latest is not None and latest.icon_path is not None,
            "installed": installed,
            "update_available": latest is not None
            and installed is not None
            and is_newer(latest.version, installed.version),
        }
    )


def _version_item(row: StorePackageVersionTable) -> StoreVersionItem:
    return StoreVersionItem.model_validate(
        {
            "version": row.version,
            "status": StoreVersionStatus(row.status),
            "prerelease": is_prerelease(row.version),
            "risk": row.risk,
            "published_at": row.published_at,
        }
    )


def package_out(
    package: StorePackageTable,
    versions: Sequence[StorePackageVersionTable],
    tool: InstalledToolTable | None,
    *,
    web_url: str | None,
) -> StorePackageOut:
    """versions 不含吊销的。web_url 是仓库首页的地址。"""
    rows = {row.version: row for row in versions}
    item = package_item(package, rows.get(package.latest_version or ""), tool)
    return StorePackageOut(
        **item.model_dump(),
        versions=[_version_item(rows[version]) for version in newest_first(rows)],
        # 和 store/web/src/router 里的包详情页一致
        web_url=f"{web_url.rstrip('/')}/packages/{package.id}" if web_url else None,
    )


def version_out(
    package: StorePackageTable,
    row: StorePackageVersionTable,
    *,
    blocks: list[InstallBlockOut],
    changes: PermissionDiffOut | None,
) -> StoreVersionOut:
    return StoreVersionOut.model_validate(
        {
            **_version_item(row).model_dump(),
            "package_id": row.package_id,
            "type": package.type,
            "platform": row.platform,
            "size": row.length,
            "sha256": row.sha256,
            "permissions": permissions_out(row.permissions or {}),
            "permissions_sha256": row.permissions_sha256,
            "has_readme": row.readme_path is not None,
            "has_icon": row.icon_path is not None,
            "blocks": blocks,
            "changes": changes,
        }
    )
