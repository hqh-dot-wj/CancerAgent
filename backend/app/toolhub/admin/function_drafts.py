"""函数工具的新建和草稿（docs/design/executor-v1.md 10.1、10.2、10.8）。

- 新建：工具是 type function、source manual、认证 none、凭据范围 shared，超时、并发、限流取默认
  值；草稿里是默认代码（把文本转成大写）。同一个事务里写工具、草稿、全员「使用」的默认授权、
  审计（沿用 MCP 注册的 toolhub.tool.register）和 outbox toolhub.tool.changed。还没发布，没有
  操作，不能调用。带 Idempotency-Key 时同一个人、同样的请求体只建一次；
- 改草稿：整份替换，带草稿的 If-Match，不影响线上；按 10.3、10.4 的规则校验；第一次发布以后
  不能改操作名。确实有变化时 version 加 1、记审计 toolhub.function.update（摘要里不放代码）。
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from app.core.etag import assert_if_match
from app.core.utils import utcnow
from app.core.utils.ids import new_prefixed_id
from app.iam.permissions import EVERYONE, ResourceType
from app.iam.ports import GrantRecord
from app.toolhub.admin.context import AdminContext, AuditTarget, create_once, toolhub_event
from app.toolhub.admin.function_schema import check_draft
from app.toolhub.admin.function_tools import (
    UPDATE_ACTION,
    current_version,
    draft_etag,
    locked_function_tool,
    require_draft,
    require_function_tool,
    touch_draft,
)
from app.toolhub.admin.function_views import draft_out
from app.toolhub.admin.tools_service import (
    REGISTER_ACTION,
    TOOL_CHANGED_TOPIC,
    TOOL_RESOURCE,
    audited,
    tool_changed_payload,
    tool_target,
)
from app.toolhub.admin.tools_views import function_tool_out
from app.toolhub.enums import (
    AuthKind,
    CredentialMode,
    SyncStatus,
    ToolSource,
    ToolStatus,
    ToolType,
)
from app.toolhub.errors import function_operation_immutable, tool_name_duplicate
from app.toolhub.function_tables import FUNCTION_MEMORY_DEFAULT_MB, ToolFunctionDraftTable
from app.toolhub.resources import DEFAULT_GRANT_LEVEL
from app.toolhub.schemas.functions import FunctionCreateIn, FunctionDraftIn, FunctionDraftOut
from app.toolhub.schemas.tools import ToolOut
from app.toolhub.tables import (
    MAX_CONCURRENCY_DEFAULT,
    RATE_LIMIT_DEFAULT,
    TIMEOUT_MS_DEFAULT,
    TOOL_ID_PREFIX,
    InstalledToolTable,
)

__all__ = [
    "DEFAULT_DESCRIPTION",
    "DEFAULT_OPERATION",
    "DEFAULT_SOURCE",
    "FUNCTION_CREATE_SCOPE",
    "create_function_tool",
    "default_config_schema",
    "default_input_schema",
    "get_draft",
    "source_sha256",
    "update_draft",
]

FUNCTION_CREATE_SCOPE = "toolhub.function.create"
DEFAULT_OPERATION = "run"
DEFAULT_DESCRIPTION = "把文本转成大写。"
DEFAULT_SOURCE = '''def main(*, text: str, ctx) -> dict:
    """把文本转成大写。

    Args:
        text: 要转换的文本
    """
    return {"result": text.upper()}
'''
# 草稿里会改的列，按 FunctionDraftIn 的顺序
DRAFT_FIELDS = (
    "operation",
    "description",
    "source",
    "input_schema",
    "output_schema",
    "config_schema",
    "allowed_domains",
    "memory_mb",
    "side_effect",
)


def default_input_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"text": {"type": "string", "description": "要转换的文本"}},
        "required": ["text"],
        "additionalProperties": False,
    }


def default_config_schema() -> dict[str, Any]:
    return {"type": "object", "properties": {}}


def source_sha256(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 新建


def _new_tool(ctx: AdminContext, data: FunctionCreateIn, now: datetime) -> InstalledToolTable:
    """库里的默认值要等 flush 才填上，这里全部写明：内存实现和响应都直接读这些列。"""
    return InstalledToolTable(
        id=new_prefixed_id(TOOL_ID_PREFIX),
        name=data.name,
        description=data.description,
        type=ToolType.FUNCTION.value,
        source=ToolSource.MANUAL.value,
        status=ToolStatus.ENABLED.value,
        auth_kind=AuthKind.NONE.value,
        auth_header_names=[],
        credential_mode=CredentialMode.SHARED.value,
        timeout_ms=TIMEOUT_MS_DEFAULT,
        max_concurrency=MAX_CONCURRENCY_DEFAULT,
        rate_limit_per_minute=RATE_LIMIT_DEFAULT,
        sync_status=SyncStatus.OK.value,
        sync_warnings=[],
        sync_failures=0,
        config={},
        secret_hints={},
        required_config=[],
        created_by=ctx.principal.user_id,
        version=1,
        created_at=now,
        updated_at=now,
    )


def _new_draft(ctx: AdminContext, tool_id: str, now: datetime) -> ToolFunctionDraftTable:
    return ToolFunctionDraftTable(
        tool_id=tool_id,
        operation=DEFAULT_OPERATION,
        description=DEFAULT_DESCRIPTION,
        source=DEFAULT_SOURCE,
        input_schema=default_input_schema(),
        output_schema=None,
        config_schema=default_config_schema(),
        allowed_domains=[],
        memory_mb=FUNCTION_MEMORY_DEFAULT_MB,
        side_effect=True,
        updated_by=ctx.principal.user_id,
        version=1,
        created_at=now,
        updated_at=now,
    )


async def _grant_everyone_use(ctx: AdminContext, tool_id: str) -> dict[str, Any]:
    """全员「使用」的默认授权，经请求的 IAM 存储写（同一个会话、同一个事务）。

    写法同 resources.grant_everyone_use，返回写进审计摘要的 default_grant（agent-v1.md 18.3）。
    """
    await ctx.iam.upsert_resource_grant(
        GrantRecord(
            resource_type=ResourceType.TOOL,
            resource_id=tool_id,
            subject=EVERYONE,
            level=DEFAULT_GRANT_LEVEL,
            granted_by=ctx.principal.user_id,
            granted_at=utcnow(),
        )
    )
    return {
        "subject_type": EVERYONE.type.value,
        "subject_id": EVERYONE.id,
        "level": int(DEFAULT_GRANT_LEVEL),
    }


async def _create(ctx: AdminContext, data: FunctionCreateIn) -> ToolOut:
    store = ctx.stores.functions
    if await store.is_name_taken(data.name):
        raise tool_name_duplicate()
    now = utcnow()
    tool = _new_tool(ctx, data, now)
    await store.add_tool(tool, _new_draft(ctx, tool.id, now))
    summary = {
        "name": tool.name,
        "type": tool.type,
        "credential_mode": tool.credential_mode,
        "default_grant": await _grant_everyone_use(ctx, tool.id),
    }
    await ctx.audit.record(toolhub_event(ctx, REGISTER_ACTION, tool_target(tool), summary))
    await ctx.stores.enqueue_event(TOOL_CHANGED_TOPIC, tool_changed_payload(tool))
    return await function_tool_out(ctx, tool)


async def create_function_tool(
    ctx: AdminContext, data: FunctionCreateIn, *, idempotency_key: str | None
) -> ToolOut:
    target = AuditTarget(TOOL_RESOURCE, None, data.name)
    event = toolhub_event(ctx, REGISTER_ACTION, target, {"name": data.name, "type": "function"})
    async with audited(ctx, event):
        return await create_once(
            ctx,
            scope=FUNCTION_CREATE_SCOPE,
            key=idempotency_key,
            payload=data,
            create=lambda: _create(ctx, data),
            model=ToolOut,
        )


# ---------------------------------------------------------------- 草稿


async def get_draft(ctx: AdminContext, tool_id: str) -> FunctionDraftOut:
    tool = await require_function_tool(ctx, tool_id)
    draft = await require_draft(ctx, tool)
    return draft_out(tool, draft, await current_version(ctx, tool))


def _apply_draft(
    draft: ToolFunctionDraftTable, data: FunctionDraftIn, domains: list[str]
) -> list[str]:
    """写进草稿，返回变了的列名。"""
    values: dict[str, Any] = {field: getattr(data, field) for field in DRAFT_FIELDS}
    values["allowed_domains"] = domains
    changed = [field for field in DRAFT_FIELDS if getattr(draft, field) != values[field]]
    for field in changed:
        setattr(draft, field, values[field])
    return changed


async def update_draft(
    ctx: AdminContext, tool_id: str, data: FunctionDraftIn, *, if_match: str | None
) -> FunctionDraftOut:
    tool = await locked_function_tool(ctx, tool_id)
    draft = await require_draft(ctx, tool, lock=True)
    assert_if_match(if_match, draft_etag(draft))
    version = await current_version(ctx, tool)
    event = toolhub_event(ctx, UPDATE_ACTION, tool_target(tool), {"operation": data.operation})
    async with audited(ctx, event):
        if tool.current_version_id is not None and data.operation != draft.operation:
            raise function_operation_immutable(draft.operation)
        domains = check_draft(data)
    changed = _apply_draft(draft, data, domains)
    if not changed:
        return draft_out(tool, draft, version)
    touch_draft(draft, ctx.principal.user_id)
    await ctx.stores.flush()
    summary = {
        "operation": draft.operation,
        "changed": changed,
        "source_sha256": source_sha256(draft.source),
    }
    await ctx.audit.record(toolhub_event(ctx, UPDATE_ACTION, tool_target(tool), summary))
    return draft_out(tool, draft, version)
