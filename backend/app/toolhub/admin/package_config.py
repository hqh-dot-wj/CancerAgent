"""从仓库装的工具的配置（docs/design/store-v1.md 7.3、7.6）。

- PUT /tools/{id}/package/config：校验、合并、加密和函数工具的一样（function_config.py），配置项取
  当前版本清单的 config；
- 换版本以后留下还用得上的值：新版本里没有的、类型对不上的、明文和密钥互换了的都删掉。shared 的工具
  改工具上的，per_binding 的改各绑定上的；
- 密钥是合在一起加密的，删一项要解开重新加密。解不开时不换版本，409 PACKAGE_SECRETS_UNREADABLE：可能
  只是主密钥没配全，不能悄悄丢掉。重新填写以后再换；一项都不用删时不解密，密文原样留着。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.core.etag import assert_if_match
from app.toolhub.admin.context import AdminContext, touch
from app.toolhub.admin.function_config import write_tool_config
from app.toolhub.admin.function_values import (
    CONFIG_PATH,
    ConfigItems,
    config_items,
    normalized_config,
    seal_secrets,
    stored_secrets,
    value_issues,
)
from app.toolhub.admin.package_tools import locked_package_tool
from app.toolhub.admin.tools_views import package_tool_out, tool_etag
from app.toolhub.enums import CredentialMode
from app.toolhub.execution.secrets import SecretColumn
from app.toolhub.package_errors import package_secrets_unreadable
from app.toolhub.packages.manifests import config_schema_of
from app.toolhub.schemas.functions import FunctionConfigIn
from app.toolhub.schemas.tools import ToolOut
from app.toolhub.tables import InstalledToolTable, ToolBindingTable

__all__ = ["CONFIG_ACTION", "keep_usable_config", "update_package_config"]

CONFIG_ACTION = "toolhub.package.config"


async def update_package_config(
    ctx: AdminContext, tool_id: str, data: FunctionConfigIn, *, if_match: str | None
) -> ToolOut:
    tool = await locked_package_tool(ctx, tool_id)
    assert_if_match(if_match, tool_etag(tool))
    schema = config_schema_of(tool.manifest)
    await write_tool_config(ctx, tool, data, schema=schema, action=CONFIG_ACTION)
    return await package_tool_out(ctx, tool)


# ---------------------------------------------------------------- 换版本以后


def _usable(items: ConfigItems, config: Mapping[str, Any]) -> dict[str, Any]:
    kept = {
        name: value
        for name, value in config.items()
        if not value_issues(items, {name: value}, CONFIG_PATH)
    }
    return normalized_config(items, kept)


def _binding_named(row: InstalledToolTable | ToolBindingTable) -> str | None:
    """密钥在绑定上时说清楚是哪一个：要到那个智能体里去填。"""
    if isinstance(row, ToolBindingTable):
        return f"绑定 {row.alias}（智能体 {row.agent_id}）"
    return None


def _keep_secrets(
    ctx: AdminContext,
    row: InstalledToolTable | ToolBindingTable,
    column: SecretColumn,
    items: ConfigItems,
) -> list[str]:
    """返回删掉的密钥项名；一项都不用删时不解密。"""
    gone = [name for name in row.secret_hints if name not in items.secret]
    if not gone:
        return []
    cipher = ctx.require_cipher()
    values = stored_secrets(cipher, column, row.id, row.secret_enc)
    if values is None:
        raise package_secrets_unreadable(_binding_named(row))
    kept = {name: value for name, value in values.items() if name in items.secret}
    sealed = seal_secrets(cipher, column, row.id, kept)
    row.secret_enc = sealed.secret_enc
    row.secret_hints = sealed.hints
    return gone


def _keep_on_tool(ctx: AdminContext, tool: InstalledToolTable, items: ConfigItems) -> list[str]:
    config = _usable(items, tool.config)
    gone = [name for name in tool.config if name not in config]
    if config != tool.config:
        tool.config = config
    return sorted([*gone, *_keep_secrets(ctx, tool, SecretColumn.TOOL_CREDENTIAL, items)])


def _keep_on_binding(ctx: AdminContext, binding: ToolBindingTable, items: ConfigItems) -> bool:
    """改过时返回真。"""
    config = _usable(items, binding.config_override)
    changed = config != binding.config_override
    if changed:
        binding.config_override = config
    gone = _keep_secrets(ctx, binding, SecretColumn.BINDING_CREDENTIAL, items)
    if not changed and not gone:
        return False
    touch(binding)
    return True


async def keep_usable_config(
    ctx: AdminContext, tool: InstalledToolTable, schema: Mapping[str, Any]
) -> dict[str, Any]:
    """按新版本的 schema 清理；返回并进审计摘要的几项，只有名字和个数，没删什么时是空的。"""
    items = config_items(schema)
    if tool.credential_mode != CredentialMode.PER_BINDING:
        cleared = _keep_on_tool(ctx, tool, items)
        return {"cleared_tool_config": cleared} if cleared else {}
    bindings = await ctx.stores.packages.lock_tool_bindings(tool.id)
    changed = [binding.id for binding in bindings if _keep_on_binding(ctx, binding, items)]
    return {"cleared_binding_config": len(changed)} if changed else {}
