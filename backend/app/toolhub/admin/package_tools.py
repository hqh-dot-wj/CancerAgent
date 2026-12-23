"""找从仓库装的工具和它的当前版本（docs/design/store-v1.md 7.3–7.7）。

不存在 404 TOOL_NOT_FOUND，后台注册的 409 TOOL_TYPE_MISMATCH；写之前用锁住的那一份。
"""

from __future__ import annotations

from app.toolhub.admin.context import AdminContext
from app.toolhub.enums import ToolSource
from app.toolhub.errors import tool_not_found, tool_type_mismatch
from app.toolhub.package_errors import package_version_not_found
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.tables import InstalledToolTable

__all__ = [
    "locked_package_tool",
    "require_current_version",
    "require_package_tool",
]

_NOT_PACKAGE = "这个接口只用于从仓库安装的工具"


def _ensure_package(tool: InstalledToolTable) -> InstalledToolTable:
    if tool.source != ToolSource.STORE:
        raise tool_type_mismatch(_NOT_PACKAGE)
    return tool


async def require_package_tool(ctx: AdminContext, tool_id: str) -> InstalledToolTable:
    """只读的接口、加锁之前的检查用。"""
    tool = await ctx.stores.operations.get_tool(tool_id)
    if tool is None:
        raise tool_not_found()
    return _ensure_package(tool)


async def locked_package_tool(ctx: AdminContext, tool_id: str) -> InstalledToolTable:
    """写之前锁住工具行：同一个工具的升级、切换、改配置、卸载互斥。"""
    tool = await ctx.stores.packages.lock_tool(tool_id)
    if tool is None:
        raise tool_not_found()
    return _ensure_package(tool)


async def require_current_version(
    ctx: AdminContext, tool: InstalledToolTable
) -> ToolPackageVersionTable:
    """按版本号找，不按状态：当前版本被吊销以后，状态是 revoked。"""
    row = await ctx.stores.packages.get_version(tool.id, str(tool.package_version))
    if row is None:
        raise package_version_not_found()
    return row
