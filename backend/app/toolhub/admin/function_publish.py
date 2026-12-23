"""函数工具的发布、版本和回滚（docs/design/executor-v1.md 10.1、10.2、10.7、10.8）。

发布（带草稿的 If-Match）在一个事务里：
1. 校验草稿（和改草稿同样的规则），在沙箱里 analyze 一次、核对签名；
2. 草稿和当前版本完全相同时不建新版本，原样返回当前版本（重试不会多出版本，也不用连 executor）；
3. 建版本：number 是 max + 1，各列从草稿复制，另存代码的 SHA-256 和 analyze 的结果；
4. 工具的 current_version_id 指向它、required_config 按它的 config_schema 算、version 加 1；
5. 操作行（只有一行，名字是操作名）：current、approved 两份定义都取这个版本，复核状态恒为
   approved，approved_by/approved_at 是版本的发布人和发布时间，side_effect 取版本的、来源 admin；
6. outbox toolhub.operations.changed（写法同 MCP 同步），审计 toolhub.function.publish（摘要只有
   版本号、操作名和代码的 SHA-256）。
工具级、绑定上已经存的配置值不动：新版本里没有的项留着，回滚回去还能用。

回滚：当前版本指回某个旧版本，操作的定义、side_effect、required_config 跟着换，outbox 和审计
toolhub.function.activate。已经是当前版本的原样返回。版本列表新的在前，不含代码。
"""

from __future__ import annotations

from datetime import datetime
from http import HTTPStatus
from typing import Any

from app.core.errors import AppError
from app.core.etag import assert_if_match
from app.core.pagination import CursorPage, CursorPayload, decode_cursor, encode_cursor
from app.core.utils import utcnow
from app.core.utils.ids import new_prefixed_id
from app.toolhub.admin.context import AdminContext, toolhub_event
from app.toolhub.admin.function_analysis import analysis_json, analyze_or_fail, signature_issues
from app.toolhub.admin.function_drafts import DRAFT_FIELDS, source_sha256
from app.toolhub.admin.function_schema import check_draft
from app.toolhub.admin.function_tools import (
    ACTIVATE_ACTION,
    PUBLISH_ACTION,
    current_version,
    draft_etag,
    locked_function_tool,
    require_draft,
    require_function_tool,
    touch_tool,
)
from app.toolhub.admin.function_views import version_item, version_out
from app.toolhub.admin.review import OPERATIONS_CHANGED_TOPIC
from app.toolhub.admin.tools_service import audited, tool_target
from app.toolhub.admin.tools_views import function_tool_out
from app.toolhub.enums import ReviewStatus, SideEffectSource, ToolStatus
from app.toolhub.errors import function_signature_mismatch, function_version_not_found, tool_revoked
from app.toolhub.function_rules import required_config_names
from app.toolhub.function_tables import (
    FUNCTION_VERSION_ID_PREFIX,
    ToolFunctionDraftTable,
    ToolFunctionVersionTable,
)
from app.toolhub.mcp.discovery import definition_hash
from app.toolhub.schemas.functions import FunctionPublishIn, FunctionVersionItem, FunctionVersionOut
from app.toolhub.schemas.tools import ToolOut
from app.toolhub.tables import InstalledToolTable, ToolOperationTable

__all__ = [
    "activate_version",
    "get_version",
    "list_versions",
    "operation_definition",
    "publish_function",
]

OPERATION_POSITION = 0


def operation_definition(version: ToolFunctionVersionTable) -> dict[str, Any]:
    """操作行的定义（10.1）：title 就是操作名，annotations 为空。"""
    return {
        "title": version.operation,
        "description": version.description,
        "inputSchema": version.input_schema,
        "outputSchema": version.output_schema,
        "annotations": {},
    }


def _same(draft: ToolFunctionDraftTable, version: ToolFunctionVersionTable) -> bool:
    return all(getattr(draft, field) == getattr(version, field) for field in DRAFT_FIELDS)


def _new_version(
    ctx: AdminContext,
    draft: ToolFunctionDraftTable,
    number: int,
    extra: dict[str, Any],
) -> ToolFunctionVersionTable:
    """extra 是 analysis 和 note。"""
    columns = {field: getattr(draft, field) for field in DRAFT_FIELDS}
    return ToolFunctionVersionTable(
        id=new_prefixed_id(FUNCTION_VERSION_ID_PREFIX),
        tool_id=draft.tool_id,
        number=number,
        source_sha256=source_sha256(draft.source),
        created_by=ctx.principal.user_id,
        created_at=utcnow(),
        **columns,
        **extra,
    )


def _operation_row(
    tool: InstalledToolTable, version: ToolFunctionVersionTable, now: datetime
) -> ToolOperationTable:
    row = ToolOperationTable(
        tool_id=tool.id,
        name=version.operation,
        position=OPERATION_POSITION,
        warnings=[],
        first_seen_at=now,
    )
    _refresh_operation(row, version, now)
    return row


def _refresh_operation(
    row: ToolOperationTable, version: ToolFunctionVersionTable, now: datetime
) -> None:
    definition = operation_definition(version)
    digest = definition_hash(definition)
    row.current_definition = definition
    row.current_hash = digest
    row.approved_definition = definition
    row.approved_hash = digest
    row.review_status = ReviewStatus.APPROVED.value
    row.approved_by = version.created_by
    row.approved_at = version.created_at
    row.side_effect = version.side_effect
    row.side_effect_source = SideEffectSource.ADMIN.value
    row.enabled = True
    row.last_seen_at = now


async def _point_to(
    ctx: AdminContext, tool: InstalledToolTable, version: ToolFunctionVersionTable
) -> None:
    """当前版本指向它；操作行跟着换，写 outbox。"""
    now = utcnow()
    tool.current_version_id = version.id
    tool.required_config = required_config_names(version.config_schema)
    touch_tool(tool)
    row = await ctx.stores.operations.lock_operation(tool.id, version.operation)
    if row is None:
        await ctx.stores.functions.add_operation(_operation_row(tool, version, now))
    else:
        _refresh_operation(row, version, now)
    await ctx.stores.flush()
    payload = {
        "tool_id": tool.id,
        "operations": [{"name": version.operation, "review_status": ReviewStatus.APPROVED.value}],
    }
    await ctx.stores.enqueue_event(OPERATIONS_CHANGED_TOPIC, payload)


def _version_summary(version: ToolFunctionVersionTable) -> dict[str, Any]:
    return {
        "number": version.number,
        "operation": version.operation,
        "source_sha256": version.source_sha256,
    }


# ---------------------------------------------------------------- 发布


async def _publish(
    ctx: AdminContext,
    tool: InstalledToolTable,
    draft: ToolFunctionDraftTable,
    data: FunctionPublishIn,
) -> ToolFunctionVersionTable:
    if tool.status == ToolStatus.REVOKED:
        raise tool_revoked("发布")
    check_draft(draft, stored=True)
    current = await current_version(ctx, tool)
    if current is not None and _same(draft, current):
        return current
    analysis = await analyze_or_fail(ctx, draft.source)
    issues = signature_issues(analysis, draft.input_schema)
    if issues:
        raise function_signature_mismatch(issues)
    store = ctx.stores.functions
    number = await store.last_version_number(tool.id) + 1
    extra = {"analysis": analysis_json(analysis), "note": data.note}
    version = _new_version(ctx, draft, number, extra)
    await store.add_version(version)
    await _point_to(ctx, tool, version)
    event = toolhub_event(ctx, PUBLISH_ACTION, tool_target(tool), _version_summary(version))
    await ctx.audit.record(event)
    return version


async def publish_function(
    ctx: AdminContext, tool_id: str, data: FunctionPublishIn, *, if_match: str | None
) -> FunctionVersionOut:
    tool = await locked_function_tool(ctx, tool_id)
    draft = await require_draft(ctx, tool, lock=True)
    assert_if_match(if_match, draft_etag(draft))
    event = toolhub_event(ctx, PUBLISH_ACTION, tool_target(tool), {"operation": draft.operation})
    async with audited(ctx, event):
        version = await _publish(ctx, tool, draft, data)
    return version_out(version, tool)


# ---------------------------------------------------------------- 版本与回滚


def _invalid_cursor() -> AppError:
    return AppError(
        status_code=HTTPStatus.BAD_REQUEST,
        code="INVALID_CURSOR",
        title="分页游标无效",
        detail="无法解析请求传入的分页 cursor 参数",
    )


def _cursor_number(cursor: str) -> int:
    payload = decode_cursor(cursor)
    try:
        number = int(payload.sort_value)
    except ValueError as exc:
        raise _invalid_cursor() from exc
    if number < 1:
        raise _invalid_cursor()
    return number


async def list_versions(
    ctx: AdminContext, tool_id: str, *, cursor: str | None, limit: int
) -> CursorPage[FunctionVersionItem]:
    tool = await require_function_tool(ctx, tool_id)
    store = ctx.stores.functions
    before = _cursor_number(cursor) if cursor is not None else None
    rows = await store.list_versions(tool.id, before_number=before, limit=limit + 1)
    page = rows[:limit]
    has_more = len(rows) > limit
    last = page[-1] if has_more and page else None
    next_cursor = (
        encode_cursor(CursorPayload(sort_value=str(last.number), id=last.id)) if last else None
    )
    return CursorPage[FunctionVersionItem](
        items=[version_item(row, tool) for row in page],
        next_cursor=next_cursor,
        has_more=has_more,
        total=await store.count_versions(tool.id),
        total_capped=False,
    )


async def get_version(ctx: AdminContext, tool_id: str, version_id: str) -> FunctionVersionOut:
    tool = await require_function_tool(ctx, tool_id)
    row = await ctx.stores.functions.get_version(tool.id, version_id)
    if row is None:
        raise function_version_not_found()
    return version_out(row, tool)


async def activate_version(ctx: AdminContext, tool_id: str, version_id: str) -> ToolOut:
    tool = await locked_function_tool(ctx, tool_id)
    version = await ctx.stores.functions.get_version(tool.id, version_id)
    if version is None:
        raise function_version_not_found()
    event = toolhub_event(ctx, ACTIVATE_ACTION, tool_target(tool), {"number": version.number})
    async with audited(ctx, event):
        if tool.status == ToolStatus.REVOKED:
            raise tool_revoked("回滚")
    if tool.current_version_id == version.id:
        return await function_tool_out(ctx, tool)
    previous = await current_version(ctx, tool)
    await _point_to(ctx, tool, version)
    summary = {
        **_version_summary(version),
        "previous_number": previous.number if previous is not None else None,
    }
    await ctx.audit.record(toolhub_event(ctx, ACTIVATE_ACTION, tool_target(tool), summary))
    return await function_tool_out(ctx, tool)
