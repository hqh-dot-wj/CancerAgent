"""per_binding 的函数工具、技能，绑定上的配置和密钥（executor-v1.md 10.4，toolhub-v1.md 7.1，
store-v1.md 7.6）。

- 只有 per_binding 的函数工具、技能的绑定能带 config_override.config、secrets：shared 的 400
  CREDENTIAL_MODE_MISMATCH（值在工具上）；MCP 工具的绑定只有 credential，带了 400
  CREDENTIAL_KIND_MISMATCH；
- 按工具当前版本的 config_schema 校验（从仓库装的取清单的 config）：400 FUNCTION_CONFIG_INVALID
  （issues 的路径在 /config_override 下）、SECRET_TOO_SHORT；不要求必填项都填上，缺的绑定不能调用
  （FUNCTION_CONFIG_MISSING、PACKAGE_CONFIG_MISSING，运行时 TOOL_UNAVAILABLE）；
- config 存进 config_override（整份替换，不传不改）；secrets 合成一个 JSON 对象加密进 secret_enc
  （AAD 是 tool_binding_secret 加绑定 ID），每项的提示进 secret_hints；给了值的改掉、给 null 的
  清掉、没给的不动；存着的解不开时当作没有旧值，只留这次填的。审计里只有配置项名。
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import SecretStr

from app.core.crypto import EnvelopeCipher
from app.toolhub.admin.context import AdminContext
from app.toolhub.admin.function_values import (
    check_values,
    config_items,
    normalized_config,
    save_secrets,
)
from app.toolhub.enums import CredentialMode, ToolSource, ToolType
from app.toolhub.errors import credential_kind_mismatch, credential_mode_mismatch
from app.toolhub.execution.secrets import SecretColumn
from app.toolhub.packages.manifests import config_schema_of
from app.toolhub.schemas.bindings import BindingConfigOverrideIn
from app.toolhub.tables import InstalledToolTable, ToolBindingTable

__all__ = [
    "BindingConfigPlan",
    "apply_binding_config",
    "binding_config_plan",
    "binding_config_schema",
    "binding_config_schemas",
    "carries_function_config",
]

BINDING_PATHS = ("/config_override/config", "/config_override/secrets")


@dataclass(frozen=True, slots=True)
class BindingConfigPlan:
    """校验过的修改：config 为 None 时不改；secrets 是逐项的修改（值或 None）。"""

    config: dict[str, Any] | None
    secrets: Mapping[str, SecretStr | None]


def carries_function_config(tool: InstalledToolTable) -> bool:
    """配置值在绑定上：per_binding 的函数工具、技能。"""
    return tool.type != ToolType.MCP and tool.credential_mode == CredentialMode.PER_BINDING


async def binding_config_schema(
    ctx: AdminContext, tool: InstalledToolTable
) -> Mapping[str, Any] | None:
    """值在绑定上的工具，当前版本的 config_schema；别的工具、还没发布过的为空。"""
    return (await binding_config_schemas(ctx, [tool])).get(tool.id)


async def binding_config_schemas(
    ctx: AdminContext, tools: Collection[InstalledToolTable]
) -> dict[str, Mapping[str, Any]]:
    """工具 ID → 当前版本的 config_schema。从仓库装的在工具行的清单里，后台编写的一次取齐各版本。"""
    carrying = [tool for tool in tools if carries_function_config(tool)]
    schemas = {
        tool.id: config_schema_of(tool.manifest)
        for tool in carrying
        if tool.source == ToolSource.STORE
    }
    wanted = {
        tool.id: tool.current_version_id
        for tool in carrying
        if tool.id not in schemas and tool.current_version_id is not None
    }
    versions = await ctx.stores.functions.get_versions(set(wanted.values()))
    return schemas | {
        tool_id: versions[version_id].config_schema
        for tool_id, version_id in wanted.items()
        if version_id in versions
    }


def binding_config_plan(
    tool: InstalledToolTable,
    schema: Mapping[str, Any] | None,
    override: BindingConfigOverrideIn | None,
) -> BindingConfigPlan | None:
    """没带 config、secrets 时为 None；带了就按工具的写法和 config_schema 校验。"""
    if override is None or (override.config is None and override.secrets is None):
        return None
    if tool.type == ToolType.MCP:
        raise credential_kind_mismatch("MCP 工具的绑定只能带 credential")
    if tool.credential_mode != CredentialMode.PER_BINDING:
        raise credential_mode_mismatch("工具用工具级的配置，绑定不能自带配置")
    items = config_items(schema)
    secrets = override.secrets or {}
    check_values(items, override.config or {}, secrets, paths=BINDING_PATHS)
    config = normalized_config(items, override.config) if override.config is not None else None
    return BindingConfigPlan(config=config, secrets=secrets)


def apply_binding_config(
    cipher: Callable[[], EnvelopeCipher], binding: ToolBindingTable, plan: BindingConfigPlan | None
) -> dict[str, Any]:
    """写进绑定，返回审计用的变化（只有配置项名）；没有变化时是空的。cipher 用到时才取。"""
    if plan is None:
        return {}
    changes: dict[str, Any] = {}
    if plan.config is not None and plan.config != binding.config_override:
        changes["config"] = {"old": sorted(binding.config_override), "new": sorted(plan.config)}
        binding.config_override = plan.config
    secrets = save_secrets(cipher, SecretColumn.BINDING_CREDENTIAL, binding, plan.secrets)
    if any(secrets.values()):
        changes["secrets"] = secrets
    return changes
