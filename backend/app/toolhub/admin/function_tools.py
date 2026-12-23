"""函数工具后台服务共用的几样（docs/design/executor-v1.md 10.2–10.8）。

- 找工具：不存在 404 TOOL_NOT_FOUND，不是后台编写的函数工具 409 TOOL_TYPE_MISMATCH（从仓库装的
  函数包没有草稿和版本，换版本、改配置走 packages 的接口）；写之前用锁住的那一份；
- 草稿的 ETag 和工具的是两个：改草稿、发布带草稿的，改配置带工具的；
- 审计动作和审计目标：事件都记在工具上，摘要里不放代码和密钥。
"""

from __future__ import annotations

from app.core.utils import utcnow
from app.toolhub.admin.context import AdminContext
from app.toolhub.enums import ToolSource, ToolType
from app.toolhub.errors import tool_not_found, tool_type_mismatch
from app.toolhub.function_tables import ToolFunctionDraftTable, ToolFunctionVersionTable
from app.toolhub.schemas.common import row_etag
from app.toolhub.tables import InstalledToolTable

__all__ = [
    "ACTIVATE_ACTION",
    "CONFIG_ACTION",
    "DRAFT_TABLE",
    "PUBLISH_ACTION",
    "TEST_ACTION",
    "UPDATE_ACTION",
    "current_version",
    "draft_etag",
    "ensure_function",
    "locked_function_tool",
    "require_draft",
    "require_function_tool",
    "touch_draft",
    "touch_tool",
]

UPDATE_ACTION = "toolhub.function.update"
PUBLISH_ACTION = "toolhub.function.publish"
ACTIVATE_ACTION = "toolhub.function.activate"
TEST_ACTION = "toolhub.function.test"
CONFIG_ACTION = "toolhub.function.config"
DRAFT_TABLE = ToolFunctionDraftTable.__tablename__
_NOT_AUTHORED = "这个接口只用于后台编写的函数工具"


def draft_etag(draft: ToolFunctionDraftTable) -> str:
    return row_etag(DRAFT_TABLE, draft.tool_id, draft.version)


def ensure_function(tool: InstalledToolTable) -> InstalledToolTable:
    if tool.type != ToolType.FUNCTION or tool.source == ToolSource.STORE:
        raise tool_type_mismatch(_NOT_AUTHORED)
    return tool


async def require_function_tool(ctx: AdminContext, tool_id: str) -> InstalledToolTable:
    """只读的接口用：不加锁。"""
    tool = await ctx.stores.operations.get_tool(tool_id)
    if tool is None:
        raise tool_not_found()
    return ensure_function(tool)


async def locked_function_tool(ctx: AdminContext, tool_id: str) -> InstalledToolTable:
    """写之前锁住工具行：同一个工具的改草稿、发布、回滚、改配置互斥。"""
    tool = await ctx.stores.functions.lock_tool(tool_id)
    if tool is None:
        raise tool_not_found()
    return ensure_function(tool)


async def require_draft(
    ctx: AdminContext, tool: InstalledToolTable, *, lock: bool = False
) -> ToolFunctionDraftTable:
    """草稿和工具一起建、一起删，找不到时按工具不存在处理。"""
    store = ctx.stores.functions
    draft = await (store.lock_draft(tool.id) if lock else store.get_draft(tool.id))
    if draft is None:
        raise tool_not_found()
    return draft


async def current_version(
    ctx: AdminContext, tool: InstalledToolTable
) -> ToolFunctionVersionTable | None:
    """当前版本；还没发布过时为空。"""
    if tool.current_version_id is None:
        return None
    return await ctx.stores.functions.get_version(tool.id, tool.current_version_id)


def touch_draft(draft: ToolFunctionDraftTable, user_id: str) -> None:
    draft.version += 1
    draft.updated_at = utcnow()
    draft.updated_by = user_id


def touch_tool(tool: InstalledToolTable) -> None:
    """工具行改了：version 加 1（ETag 跟着变）。"""
    tool.version += 1
    tool.updated_at = utcnow()
