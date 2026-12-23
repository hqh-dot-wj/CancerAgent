"""函数工具接口的响应：草稿、版本、配置，以及 ToolOut.function（executor-v1.md 10.2、10.4、10.7）。

- 草稿和某个版本带代码，版本列表的一行不带；
- 配置：config_schema 取当前版本的，还没发布时取草稿的；missing 是必填（写在 required 里、又没有
  default）但还没有值的项，不为空时调用报 TOOL_UNAVAILABLE；
- per_binding 的工具，工具上没有配置值，ToolOut.function.config 为空，值在各绑定上。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.toolhub.admin.context import AdminContext
from app.toolhub.admin.function_tools import current_version, draft_etag, require_draft
from app.toolhub.enums import CredentialMode
from app.toolhub.function_rules import missing_config, required_config_names
from app.toolhub.function_tables import ToolFunctionDraftTable, ToolFunctionVersionTable
from app.toolhub.schemas.function_config import FunctionConfigOut, FunctionToolOut
from app.toolhub.schemas.functions import (
    FunctionDraftOut,
    FunctionVersionItem,
    FunctionVersionOut,
)
from app.toolhub.tables import InstalledToolTable

__all__ = [
    "config_out",
    "draft_out",
    "function_summary",
    "version_item",
    "version_out",
]


def config_out(
    schema: Mapping[str, Any] | None, config: Mapping[str, Any], hints: Mapping[str, str]
) -> FunctionConfigOut:
    required = required_config_names(schema) if schema is not None else []
    return FunctionConfigOut(
        config_schema=dict(schema) if schema is not None else None,
        config=dict(config),
        secret_hints=dict(hints),
        missing=missing_config(required, config, hints),
    )


def draft_out(
    tool: InstalledToolTable,
    draft: ToolFunctionDraftTable,
    version: ToolFunctionVersionTable | None,
) -> FunctionDraftOut:
    return FunctionDraftOut(
        tool_id=draft.tool_id,
        operation=draft.operation,
        description=draft.description,
        source=draft.source,
        input_schema=draft.input_schema,
        output_schema=draft.output_schema,
        config_schema=draft.config_schema,
        allowed_domains=list(draft.allowed_domains),
        memory_mb=draft.memory_mb,
        side_effect=draft.side_effect,
        operation_locked=tool.current_version_id is not None,
        current_version_id=tool.current_version_id,
        current_version_number=version.number if version is not None else None,
        updated_by=draft.updated_by,
        updated_at=draft.updated_at,
        etag=draft_etag(draft),
    )


def _item_fields(row: ToolFunctionVersionTable, tool: InstalledToolTable) -> dict[str, Any]:
    return {
        "id": row.id,
        "number": row.number,
        "operation": row.operation,
        "note": row.note,
        "side_effect": row.side_effect,
        "memory_mb": row.memory_mb,
        "current": row.id == tool.current_version_id,
        "created_by": row.created_by,
        "created_at": row.created_at,
    }


def version_item(row: ToolFunctionVersionTable, tool: InstalledToolTable) -> FunctionVersionItem:
    return FunctionVersionItem(**_item_fields(row, tool))


def version_out(row: ToolFunctionVersionTable, tool: InstalledToolTable) -> FunctionVersionOut:
    return FunctionVersionOut(
        **_item_fields(row, tool),
        description=row.description,
        source=row.source,
        source_sha256=row.source_sha256,
        input_schema=row.input_schema,
        output_schema=row.output_schema,
        config_schema=row.config_schema,
        allowed_domains=list(row.allowed_domains),
    )


async def function_summary(ctx: AdminContext, tool: InstalledToolTable) -> FunctionToolOut:
    """ToolOut.function：当前版本和工具级的配置。读都经 stores。"""
    version = await current_version(ctx, tool)
    config: FunctionConfigOut | None = None
    if tool.credential_mode != CredentialMode.PER_BINDING:
        if version is not None:
            schema = version.config_schema
        else:
            schema = (await require_draft(ctx, tool)).config_schema
        config = config_out(schema, tool.config, tool.secret_hints)
    return FunctionToolOut(
        current_version_id=tool.current_version_id,
        current_version_number=version.number if version is not None else None,
        operation=version.operation if version is not None else None,
        config=config,
    )
