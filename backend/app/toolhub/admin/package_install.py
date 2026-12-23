"""安装仓库里的包（docs/design/store-v1.md 7.2）。

1. 查能不能装，问运行环境，下载、解包、核对（package_download.py），都不占数据库连接；
2. 取这个包的锁，把目录、装没装过、重名再查一遍。同时来装同一个包的在这里排队，后面的看到已经装
   好了，报 PACKAGE_ALREADY_INSTALLED；
3. 写对象存储，再在一个事务里写工具（默认停用）、版本、操作、全员「使用」的默认授权、审计和
   outbox，然后提交。写库或提交失败时删掉刚写的制品（package_storage.py）。

带 Idempotency-Key 时，同一个人、同样的请求体只装一次，重复的请求回放第一次的结果。
"""

from __future__ import annotations

from typing import Any

from app.core.utils import utcnow
from app.toolhub.admin.context import (
    AdminContext,
    AuditTarget,
    create_once,
    record_change,
    toolhub_event,
)
from app.toolhub.admin.default_grant import grant_default_use
from app.toolhub.admin.package_audit import (
    INSTALL_ACTION,
    installs_counted,
    package_audited,
    version_facts,
)
from app.toolhub.admin.package_download import (
    DownloadedPackage,
    WantedVersion,
    catalog_version,
    download_package,
    ensure_same_content,
    ensure_unblocked,
    request_deadline,
)
from app.toolhub.admin.package_rows import (
    Operator,
    default_tool_name,
    new_tool,
    new_version,
    rewrite_operations,
)
from app.toolhub.admin.package_storage import saved_archive
from app.toolhub.admin.tools_service import (
    TOOL_CHANGED_TOPIC,
    TOOL_RESOURCE,
    tool_changed_payload,
    tool_target,
)
from app.toolhub.admin.tools_views import package_tool_out
from app.toolhub.enums import InstallBlock
from app.toolhub.errors import tool_name_duplicate
from app.toolhub.package_errors import install_blocked
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.schemas.packages import PackageInstallIn
from app.toolhub.schemas.tools import ToolOut
from app.toolhub.store_tables import StorePackageVersionTable
from app.toolhub.tables import InstalledToolTable, ToolOperationTable

__all__ = ["INSTALL_SCOPE", "install_package"]

INSTALL_SCOPE = "toolhub.package.install"


async def _installable(
    ctx: AdminContext, wanted: WantedVersion, *, lock: bool = False
) -> StorePackageVersionTable:
    """目录里能装的那一行；装过这个包的，有更高的版本也不能再装，要去升级。"""
    row = await catalog_version(ctx, wanted, lock=lock)
    installed = await ctx.stores.packages.get_installed(wanted.package_id)
    await ensure_unblocked(ctx, row, installed)
    if installed is not None:
        detail = f"已安装 {installed.package_version}"
        raise install_blocked(InstallBlock.PACKAGE_ALREADY_INSTALLED, detail)
    return row


def _summary(
    tool: InstalledToolTable,
    version: ToolPackageVersionTable,
    operations: list[ToolOperationTable],
    default_grant: dict[str, Any],
) -> dict[str, Any]:
    return {
        "name": tool.name,
        "type": tool.type,
        **version_facts(version),
        "network": version.permissions["network"],
        "operations": [row.name for row in operations],
        "side_effect_operations": [row.name for row in operations if row.side_effect],
        "default_grant": default_grant,
    }


async def _write(
    ctx: AdminContext, tool: InstalledToolTable, version: ToolPackageVersionTable, by: Operator
) -> ToolOut:
    """制品已经写好；提交由 saved_archive 做。"""
    operations, _ = rewrite_operations(tool.id, version.manifest, [], by)
    await ctx.stores.packages.add_tool(tool, version, operations)
    summary = _summary(tool, version, operations, await grant_default_use(ctx, tool.id))
    event = toolhub_event(ctx, INSTALL_ACTION, tool_target(tool), summary)
    await record_change(ctx, event, topic=TOOL_CHANGED_TOPIC, payload=tool_changed_payload(tool))
    return await package_tool_out(ctx, tool)


async def _store(
    ctx: AdminContext, name: str | None, downloaded: DownloadedPackage, *, deadline: float
) -> ToolOut:
    """已经取到这个包的锁，也重新查过了。"""
    package = downloaded.package
    tool_name = name or default_tool_name(package.identity.display_name)
    if await ctx.stores.packages.is_name_taken(tool_name):
        raise tool_name_duplicate()
    by = Operator(ctx.principal.user_id, utcnow())
    tool = new_tool(package, tool_name, by)
    version = new_version(tool.id, package, by)
    async with saved_archive(ctx, version, downloaded.data, deadline=deadline):
        out = await _write(ctx, tool, version, by)
    return out


async def _install(ctx: AdminContext, data: PackageInstallIn) -> ToolOut:
    deadline = request_deadline()
    wanted = WantedVersion(data.package_id, data.version, data.permissions_sha256)
    async with installs_counted(ctx):
        row = await _installable(ctx, wanted)
        downloaded = await download_package(ctx, wanted, row, deadline=deadline)
        await ctx.stores.packages.lock_package(wanted.package_id)
        ensure_same_content(await _installable(ctx, wanted, lock=True), downloaded.package.sha256)
        return await _store(ctx, data.name, downloaded, deadline=deadline)


async def install_package(
    ctx: AdminContext, data: PackageInstallIn, *, idempotency_key: str | None
) -> ToolOut:
    target = AuditTarget(TOOL_RESOURCE, None, data.name or data.package_id)
    summary = {"package_id": data.package_id, "version": data.version}
    async with package_audited(ctx, toolhub_event(ctx, INSTALL_ACTION, target, summary)):
        return await create_once(
            ctx,
            scope=INSTALL_SCOPE,
            key=idempotency_key,
            payload=data,
            create=lambda: _install(ctx, data),
            model=ToolOut,
        )
