"""升级和切换版本（docs/design/store-v1.md 7.3、7.4）。

- 升级：检查、下载、核对同安装（package_download.py）。那个版本还保留着时（装过又切走了）用原来的
  行，内容要和当时装的一样；
- 切换：只能切到保留着的版本，不看目录有没有过期，仓库关了也能用。被吊销的切不过去，制品读不出来的
  也不切；
- 两者换当前版本的做法相同（_switch）：清单、超时上限、配置、操作一起换。被吊销的工具换完变成停用，
  由管理员启用；别的状态不变；
- 升级以后超出保留数的，从最早装的开始删，刚换下来的版本排到最后，当前版本不删。制品等提交以后才
  删，删不掉只记日志。切换不会多出版本，不用删。

都在工具级生效，所有绑定马上用新的当前版本。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.utils import utcnow
from app.toolhub.admin.context import AdminContext, record_change, toolhub_event, touch
from app.toolhub.admin.package_audit import (
    ACTIVATE_ACTION,
    UPGRADE_ACTION,
    installs_counted,
    package_audited,
    version_facts,
)
from app.toolhub.admin.package_config import keep_usable_config
from app.toolhub.admin.package_download import (
    WantedVersion,
    catalog_version,
    download_package,
    ensure_same_content,
    ensure_unblocked,
    request_deadline,
)
from app.toolhub.admin.package_permissions import permission_diff
from app.toolhub.admin.package_rows import (
    OperationChanges,
    Operator,
    new_version,
    rewrite_operations,
)
from app.toolhub.admin.package_storage import discard_archives, read_archive, saved_archive
from app.toolhub.admin.package_tools import (
    locked_package_tool,
    require_current_version,
    require_package_tool,
)
from app.toolhub.admin.review import OPERATIONS_CHANGED_TOPIC
from app.toolhub.admin.tools_service import TOOL_CHANGED_TOPIC, tool_changed_payload, tool_target
from app.toolhub.admin.tools_views import package_tool_out
from app.toolhub.enums import PackageVersionStatus, ReviewStatus, StoreVersionStatus, ToolStatus
from app.toolhub.function_rules import required_config_names
from app.toolhub.package_errors import (
    package_manifest_mismatch,
    package_verification_failed,
    package_version_not_found,
    package_version_not_newer,
    package_version_revoked,
    permissions_changed,
)
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.packages.manifests import config_schema_of, timeout_limit_ms
from app.toolhub.packages.rules import InspectedPackage
from app.toolhub.packages.versions import is_newer
from app.toolhub.repo.packages import is_revoked
from app.toolhub.schemas.packages import PackageVersionIn
from app.toolhub.schemas.tools import ToolOut
from app.toolhub.store_tables import StorePackageVersionTable
from app.toolhub.tables import InstalledToolTable

__all__ = ["activate_package", "upgrade_package"]


# ---------------------------------------------------------------- 换当前版本


@dataclass(frozen=True, slots=True)
class _Target:
    row: ToolPackageVersionTable
    is_new: bool  # 还没有写进库


async def _mark_current(
    ctx: AdminContext, previous: ToolPackageVersionTable, target: _Target
) -> None:
    """一个工具只能有一个 current：先把旧的改掉写进库，再写新的。"""
    if not is_revoked(previous):
        previous.status = PackageVersionStatus.RETAINED.value
        await ctx.stores.flush()
    target.row.status = PackageVersionStatus.CURRENT.value
    if target.is_new:
        await ctx.stores.packages.add_version(target.row)


def _point_to(tool: InstalledToolTable, row: ToolPackageVersionTable) -> None:
    tool.package_version = row.version
    tool.sha256 = row.sha256
    tool.manifest = row.manifest
    tool.required_config = required_config_names(config_schema_of(row.manifest))
    tool.timeout_ms = min(tool.timeout_ms, timeout_limit_ms(row.manifest))
    if tool.status == ToolStatus.REVOKED:
        tool.status = ToolStatus.DISABLED.value
    touch(tool)


async def _operations_changed(
    ctx: AdminContext, tool: InstalledToolTable, changes: OperationChanges
) -> None:
    """写法同 MCP 同步（toolhub.operations.changed）。"""
    approved, removed = (*changes.added, *changes.changed), changes.removed
    operations = [
        *({"name": name, "review_status": ReviewStatus.APPROVED.value} for name in approved),
        *({"name": name, "review_status": ReviewStatus.REMOVED.value} for name in removed),
    ]
    if operations:
        payload = {"tool_id": tool.id, "operations": operations}
        await ctx.stores.enqueue_event(OPERATIONS_CHANGED_TOPIC, payload)


async def _switch(
    ctx: AdminContext, tool: InstalledToolTable, target: _Target, *, action: str
) -> ToolPackageVersionTable:
    """工具行已经锁住。写进库、记审计和 outbox，不提交。返回换下来的版本。"""
    store = ctx.stores.packages
    row = target.row
    previous = await require_current_version(ctx, tool)
    await _mark_current(ctx, previous, target)
    _point_to(tool, row)
    cleared = await keep_usable_config(ctx, tool, config_schema_of(row.manifest))
    by = Operator(ctx.principal.user_id, utcnow())
    existing = await store.lock_operations(tool.id)
    new_rows, changes = rewrite_operations(tool.id, row.manifest, existing, by)
    await store.add_operations(new_rows)
    diff = permission_diff(previous.version, previous.permissions, row.permissions)
    summary: dict[str, Any] = {
        **version_facts(row),
        "previous_version": previous.version,
        "permissions": diff.model_dump(mode="json", exclude={"base_version"}),
        "operations": changes.summary(),
        **cleared,
    }
    event = toolhub_event(ctx, action, tool_target(tool), summary)
    await record_change(ctx, event, topic=TOOL_CHANGED_TOPIC, payload=tool_changed_payload(tool))
    await _operations_changed(ctx, tool, changes)
    return previous


# ---------------------------------------------------------------- 升级


async def _ensure_upgradable(
    ctx: AdminContext, row: StorePackageVersionTable, tool: InstalledToolTable
) -> None:
    current = str(tool.package_version)
    if not is_newer(row.version, current):
        raise package_version_not_newer(current)
    await ensure_unblocked(ctx, row, tool)


async def _upgrade_target(
    ctx: AdminContext, tool: InstalledToolTable, package: InspectedPackage
) -> _Target:
    found = package.identity.type
    if found != tool.type:
        raise package_manifest_mismatch(f"type：包里是 {found}，已安装的是 {tool.type}")
    kept = await ctx.stores.packages.get_version(tool.id, package.identity.version)
    if kept is None:
        by = Operator(ctx.principal.user_id, utcnow())
        return _Target(new_version(tool.id, package, by), is_new=True)
    if kept.sha256 != package.sha256:
        raise package_verification_failed("内容和以前装过的这个版本不一样")
    return _Target(kept, is_new=False)


async def _drop_old_versions(
    ctx: AdminContext, tool: InstalledToolTable, previous: ToolPackageVersionTable
) -> list[str]:
    """超出保留数的版本行从最早装的删起，返回它们的制品。刚换下来的 previous 最后才删：升级以后出了
    问题，要能马上切回去。它被吊销了就切不回去，照装的先后算。"""
    rows = await ctx.stores.packages.list_versions(tool.id)
    extra = max(len(rows) - ctx.settings.toolhub_package_versions_kept, 0)
    others = [row for row in reversed(rows) if row.version != tool.package_version]
    others.sort(key=lambda row: row.id == previous.id and not is_revoked(row))
    dropped = others[:extra]
    if dropped:
        await ctx.stores.packages.delete_versions(dropped)
    return [row.object_key for row in dropped]


async def _upgrade(ctx: AdminContext, tool: InstalledToolTable, data: PackageVersionIn) -> ToolOut:
    deadline = request_deadline()
    package_id = str(tool.package_id)
    wanted = WantedVersion(package_id, data.version, data.permissions_sha256)
    row = await catalog_version(ctx, wanted)
    await _ensure_upgradable(ctx, row, tool)
    downloaded = await download_package(ctx, wanted, row, deadline=deadline)
    await ctx.stores.packages.lock_package(package_id)
    row = await catalog_version(ctx, wanted, lock=True)
    tool = await locked_package_tool(ctx, tool.id)
    await _ensure_upgradable(ctx, row, tool)
    ensure_same_content(row, downloaded.package.sha256)
    target = await _upgrade_target(ctx, tool, downloaded.package)
    async with saved_archive(ctx, target.row, downloaded.data, deadline=deadline):
        previous = await _switch(ctx, tool, target, action=UPGRADE_ACTION)
        dropped = await _drop_old_versions(ctx, tool, previous)
        out = await package_tool_out(ctx, tool)
    await discard_archives(ctx, package_id, dropped)
    return out


async def upgrade_package(ctx: AdminContext, tool_id: str, data: PackageVersionIn) -> ToolOut:
    tool = await require_package_tool(ctx, tool_id)
    summary = {"package_id": tool.package_id, "version": data.version}
    event = toolhub_event(ctx, UPGRADE_ACTION, tool_target(tool), summary)
    async with package_audited(ctx, event), installs_counted(ctx):
        return await _upgrade(ctx, tool, data)


# ---------------------------------------------------------------- 切换


async def _kept_version(
    ctx: AdminContext, tool: InstalledToolTable, data: PackageVersionIn
) -> ToolPackageVersionTable:
    """能切过去的那一行。吊销看两处：同步先写目录，再改这一行。"""
    store = ctx.stores.packages
    row = await store.get_version(tool.id, data.version)
    if row is None:
        raise package_version_not_found()
    listed = await store.get_store_version(row.package_id, row.version)
    if is_revoked(row) or (listed is not None and listed.status == StoreVersionStatus.REVOKED):
        raise package_version_revoked()
    if row.permissions_sha256 != data.permissions_sha256:
        raise permissions_changed()
    return row


async def _activate(ctx: AdminContext, tool: InstalledToolTable, data: PackageVersionIn) -> ToolOut:
    await read_archive(ctx, await _kept_version(ctx, tool, data))
    # 读制品时事务放开过，锁住以后再查一遍
    await ctx.stores.packages.lock_store_version(str(tool.package_id), data.version)
    tool = await locked_package_tool(ctx, tool.id)
    if tool.package_version != data.version:  # 等锁的时候别人可能刚切过去
        target = _Target(await _kept_version(ctx, tool, data), is_new=False)
        await _switch(ctx, tool, target, action=ACTIVATE_ACTION)
    return await package_tool_out(ctx, tool)


async def activate_package(ctx: AdminContext, tool_id: str, data: PackageVersionIn) -> ToolOut:
    """已经是当前版本的原样返回。"""
    tool = await require_package_tool(ctx, tool_id)
    if tool.package_version == data.version:
        return await package_tool_out(ctx, tool)
    summary = {"package_id": tool.package_id, "version": data.version}
    event = toolhub_event(ctx, ACTIVATE_ACTION, tool_target(tool), summary)
    async with package_audited(ctx, event):
        return await _activate(ctx, tool, data)
