"""安装、升级、切换版本、配置和技能内容（docs/design/store-v1.md 第 7 节）：接口用的入口。

- 安装在 package_install.py，升级、切换在 package_change.py。两者共用 package_download.py（查能不能
  装、下载、核对）、package_rows.py（写成行）和 package_storage.py（对象存储里的制品）；
- 配置在 package_config.py，技能的说明和文件在 package_skills.py，响应在 package_views.py；
- 卸载沿用删除工具（tools_changes.py），连同版本行和制品一起删。
"""

from __future__ import annotations

from app.toolhub.admin.context import AdminContext
from app.toolhub.admin.package_change import activate_package, upgrade_package
from app.toolhub.admin.package_config import update_package_config
from app.toolhub.admin.package_install import install_package
from app.toolhub.admin.package_skills import get_skill_file, get_tool_skill
from app.toolhub.admin.package_tools import require_package_tool
from app.toolhub.admin.package_views import tool_package_out
from app.toolhub.schemas.packages import ToolPackageOut

__all__ = [
    "activate_package",
    "get_skill_file",
    "get_tool_package",
    "get_tool_skill",
    "install_package",
    "update_package_config",
    "upgrade_package",
]


async def get_tool_package(ctx: AdminContext, tool_id: str) -> ToolPackageOut:
    """当前版本、保留的版本、目录里更高的已发布版本。"""
    return await tool_package_out(ctx, await require_package_tool(ctx, tool_id))
