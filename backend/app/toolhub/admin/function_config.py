"""函数工具工具级的配置和密钥（docs/design/executor-v1.md 10.4、10.8）。

- PUT /tools/{id}/function/config，带工具的 If-Match，只给 shared 的工具；per_binding 的 400
  CREDENTIAL_MODE_MISMATCH，值填在各绑定上；
- 按当前版本的 config_schema 校验，还没发布时按草稿的；不要求必填项都填上（缺的在 missing 里，
  调用报 TOOL_UNAVAILABLE）；
- config 整份替换；secrets 给了值的改掉、给 null 的清掉、没给的不动；密钥全部清空时 secret_enc
  为空。确实有变化时 version 加 1，审计 toolhub.function.config（摘要只有配置项名）和 outbox
  toolhub.tool.changed；
- 改 credential_mode（tools_changes.py）：改成 per_binding 时用 clear_tool_config 清掉工具级的值。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.core.etag import assert_if_match
from app.toolhub.admin.context import AdminContext, record_change, toolhub_event
from app.toolhub.admin.function_tools import (
    CONFIG_ACTION,
    current_version,
    locked_function_tool,
    require_draft,
    touch_tool,
)
from app.toolhub.admin.function_values import (
    check_values,
    config_items,
    normalized_config,
    open_secrets,
    seal_secrets,
    secret_changes,
    updated_secrets,
)
from app.toolhub.admin.tools_service import (
    TOOL_CHANGED_TOPIC,
    audited,
    tool_changed_payload,
    tool_target,
)
from app.toolhub.admin.tools_views import function_tool_out, tool_etag
from app.toolhub.enums import CredentialMode
from app.toolhub.errors import credential_mode_mismatch
from app.toolhub.execution.secrets import SecretColumn
from app.toolhub.schemas.functions import FunctionConfigIn
from app.toolhub.schemas.tools import ToolOut
from app.toolhub.tables import InstalledToolTable

__all__ = ["clear_tool_config", "tool_config_schema", "update_config"]

_PER_BINDING = "per_binding 的工具，配置填在各绑定上"


def clear_tool_config(tool: InstalledToolTable) -> list[str]:
    """改成 per_binding：工具级的配置和密钥都清掉，返回清掉的配置项名（审计用）。"""
    names = sorted({*tool.config, *tool.secret_hints})
    tool.config = {}
    tool.secret_enc = None
    tool.secret_hints = {}
    return names


async def tool_config_schema(ctx: AdminContext, tool: InstalledToolTable) -> Mapping[str, Any]:
    """当前版本的 config_schema；还没发布时取草稿的。"""
    version = await current_version(ctx, tool)
    if version is not None:
        return version.config_schema
    return (await require_draft(ctx, tool)).config_schema


async def _apply(
    ctx: AdminContext, tool: InstalledToolTable, data: FunctionConfigIn
) -> dict[str, Any] | None:
    """校验并写进工具行；没有变化时返回 None，否则返回审计摘要。"""
    if tool.credential_mode == CredentialMode.PER_BINDING:
        raise credential_mode_mismatch(_PER_BINDING)
    items = config_items(await tool_config_schema(ctx, tool))
    check_values(items, data.config, data.secrets)
    config = normalized_config(items, data.config)
    column = SecretColumn.TOOL_CREDENTIAL
    needs_cipher = bool(data.secrets) or tool.secret_enc is not None
    cipher = ctx.require_cipher() if needs_cipher else None
    current = open_secrets(cipher, column, tool.id, tool.secret_enc) if cipher else {}
    changes = secret_changes(current, data.secrets)
    secrets_changed = bool(changes["set"] or changes["cleared"])
    if config == tool.config and not secrets_changed:
        return None
    tool.config = config
    if cipher is not None and secrets_changed:
        sealed = seal_secrets(cipher, column, tool.id, updated_secrets(current, data.secrets))
        tool.secret_enc = sealed.secret_enc
        tool.secret_hints = sealed.hints
    return {
        "config": sorted(config),
        "secrets_set": changes["set"],
        "secrets_cleared": changes["cleared"],
    }


async def update_config(
    ctx: AdminContext, tool_id: str, data: FunctionConfigIn, *, if_match: str | None
) -> ToolOut:
    tool = await locked_function_tool(ctx, tool_id)
    assert_if_match(if_match, tool_etag(tool))
    async with audited(ctx, toolhub_event(ctx, CONFIG_ACTION, tool_target(tool), {})):
        summary = await _apply(ctx, tool, data)
    if summary is None:
        return await function_tool_out(ctx, tool)
    touch_tool(tool)
    await ctx.stores.flush()
    event = toolhub_event(ctx, CONFIG_ACTION, tool_target(tool), summary)
    await record_change(ctx, event, topic=TOOL_CHANGED_TOPIC, payload=tool_changed_payload(tool))
    return await function_tool_out(ctx, tool)
