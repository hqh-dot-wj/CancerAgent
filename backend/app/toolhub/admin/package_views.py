"""从仓库装的工具的响应（docs/design/store-v1.md 7.7、12.2）：ToolOut.package 和版本页签。

已装的版本取 tool_package_version，更高的版本、撤回和吊销取仓库目录：目录里没有这个包、这个版本时，
这几项为空。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping

from app.toolhub.admin.context import AdminContext
from app.toolhub.admin.function_views import config_out
from app.toolhub.admin.package_permissions import permission_diff, permissions_out
from app.toolhub.admin.package_tools import require_current_version
from app.toolhub.enums import (
    CredentialMode,
    PackageVersionStatus,
    RevokeReason,
    RiskLevel,
    StoreVersionStatus,
    ToolType,
)
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.packages.manifests import config_schema_of
from app.toolhub.packages.versions import is_newer, is_prerelease, newest_first
from app.toolhub.schemas.package_summary import PackageRevocationOut, PackageToolOut
from app.toolhub.schemas.packages import PackageVersionItem, ToolPackageOut
from app.toolhub.schemas.store import StorePublisherOut, StoreVersionItem
from app.toolhub.store_tables import StorePackageTable, StorePackageVersionTable
from app.toolhub.tables import InstalledToolTable

__all__ = ["package_summary", "tool_package_out"]

type _Catalog = Mapping[str, StorePackageVersionTable]


def _revocation(entry: StorePackageVersionTable | None) -> PackageRevocationOut | None:
    if entry is None or entry.revoked_reason is None or entry.revoked_at is None:
        return None
    return PackageRevocationOut(
        reason=RevokeReason(entry.revoked_reason),
        note=entry.revoked_note or None,
        revoked_at=entry.revoked_at,
    )


def _higher_release(
    ctx: AdminContext, listed: StorePackageTable | None, version: str
) -> str | None:
    """没启用仓库时为空：目录还留在库里，但升级不了，不提示有新版本。"""
    if listed is None or not ctx.settings.toolhub_store_enabled:
        return None
    latest = listed.latest_version
    return latest if latest is not None and is_newer(latest, version) else None


async def package_summary(ctx: AdminContext, tool: InstalledToolTable) -> PackageToolOut:
    """ToolOut.package：当前版本、目录里更高的版本、吊销信息和工具级的配置。"""
    current = await require_current_version(ctx, tool)
    store = ctx.stores.packages
    listed = await store.get_store_package(current.package_id)
    entry = await store.get_store_version(current.package_id, current.version)
    shared = tool.credential_mode != CredentialMode.PER_BINDING
    schema = config_schema_of(tool.manifest)
    return PackageToolOut(
        package_id=current.package_id,
        version=current.version,
        risk=RiskLevel(current.risk),
        latest_version=_higher_release(ctx, listed, current.version),
        withdrawn=entry is not None and entry.status == StoreVersionStatus.WITHDRAWN,
        revocation=_revocation(entry),
        config=config_out(schema, tool.config, tool.secret_hints) if shared else None,
    )


# ---------------------------------------------------------------- GET /tools/{id}/package


def _installed_item(
    row: ToolPackageVersionTable, current: ToolPackageVersionTable, catalog: _Catalog
) -> PackageVersionItem:
    changes = None
    if row.version != current.version:
        changes = permission_diff(current.version, current.permissions, row.permissions)
    return PackageVersionItem(
        version=row.version,
        status=PackageVersionStatus(row.status),
        risk=RiskLevel(row.risk),
        permissions_sha256=row.permissions_sha256,
        changes=changes,
        revocation=_revocation(catalog.get(row.version)),
        installed_by=row.installed_by,
        installed_at=row.installed_at,
    )


def _upgrades(catalog: _Catalog, version: str) -> list[StoreVersionItem]:
    """比当前版本高的已发布版本，正式版和预发布版都列。"""
    higher = [
        item
        for item, row in catalog.items()
        if row.status == StoreVersionStatus.PUBLISHED and is_newer(item, version)
    ]
    return [_upgrade_item(catalog[item]) for item in newest_first(higher)]


def _upgrade_item(row: StorePackageVersionTable) -> StoreVersionItem:
    return StoreVersionItem.model_validate(
        {
            "version": row.version,
            "status": row.status,
            "prerelease": is_prerelease(row.version),
            "risk": row.risk,
            "published_at": row.published_at,
        }
    )


def _by_version(rows: Collection[StorePackageVersionTable]) -> _Catalog:
    return {row.version: row for row in rows}


async def tool_package_out(ctx: AdminContext, tool: InstalledToolTable) -> ToolPackageOut:
    current = await require_current_version(ctx, tool)
    store = ctx.stores.packages
    listed = await store.get_store_package(current.package_id)
    catalog = _by_version(await store.list_store_versions(current.package_id))
    versions = await store.list_versions(tool.id)
    manifest = current.manifest
    base_url = ctx.settings.toolhub_store_web_url
    return ToolPackageOut(
        package_id=current.package_id,
        type=ToolType(tool.type),
        display_name=manifest["displayName"],
        summary=manifest["summary"],
        license=manifest["license"],
        homepage=manifest.get("homepage"),
        publisher=StorePublisherOut(
            name=listed.publisher_name, display_name=listed.publisher_display_name
        )
        if listed is not None
        else None,
        version=current.version,
        risk=RiskLevel(current.risk),
        permissions=permissions_out(current.permissions),
        permissions_sha256=current.permissions_sha256,
        versions=[_installed_item(row, current, catalog) for row in versions],
        upgrades=_upgrades(catalog, current.version),
        web_url=f"{base_url.rstrip('/')}/packages/{current.package_id}" if base_url else None,
    )
