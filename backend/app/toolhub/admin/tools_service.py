"""工具的列表、详情、连接测试、注册和引用页签（docs/design/toolhub-v1.md 3.3、7.3、9.2、10）。

修改、换连接、启停、删除、手动同步在 tools_changes.py。共用：
- 失败的写操作（400、409、502）记一条该动作的失败审计（独立事务）：audited；
- 连接失败按 502 MCP_CONNECT_FAILED 返回，detail 已脱敏：discover_or_fail。

注册在一个事务里写工具和操作、全员「使用」的默认授权、审计和 outbox，并定好第一次定时同步的时间；
取不到列表时什么都不保存。带 Idempotency-Key 时同一个人、同样的请求体只注册一次（指纹里的密钥换成
带密钥的摘要，admin/context.py 的 create_once）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.core.audit import AuditEvent, record_rejection
from app.core.errors import AppError
from app.core.pagination import CursorPage
from app.core.utils import utcnow
from app.core.utils.ids import new_prefixed_id
from app.iam.permissions import ResourceType
from app.iam.visibility import visible_scope
from app.toolhub.admin.context import (
    AdminContext,
    AuditTarget,
    create_once,
    find_references,
    toolhub_event,
)
from app.toolhub.admin.sync import OperationChoice, apply_success, new_operation_row
from app.toolhub.admin.tools_connect import (
    Connection,
    Discovery,
    DiscoveryError,
    check_url,
    connection_from_input,
    discover,
    encrypt_connection,
    store_connection,
)
from app.toolhub.admin.tools_views import (
    connection_test_out,
    tool_list_items,
    tool_out,
    tool_usable_items,
)
from app.toolhub.enums import AuthKind, CredentialMode, ToolSource, ToolStatus, ToolType
from app.toolhub.errors import (
    credential_mode_mismatch,
    mcp_connect_failed,
    tool_name_duplicate,
    tool_not_found,
)
from app.toolhub.execution.egress import CheckedTarget
from app.toolhub.repo.tools import (
    ToolFilters,
    add_tool,
    get_tool,
    is_name_taken,
    list_other_tool_names,
    list_tool_bindings,
    list_tools,
)
from app.toolhub.resources import grant_everyone_use
from app.toolhub.schemas.tools import (
    ConnectionTestIn,
    ConnectionTestOut,
    ToolCreateIn,
    ToolListItem,
    ToolOut,
    ToolReferenceOut,
    ToolUsableItem,
)
from app.toolhub.tables import TOOL_ID_PREFIX, InstalledToolTable

__all__ = [
    "CREATE_SCOPE",
    "REGISTER_ACTION",
    "TOOL_CHANGED_TOPIC",
    "TOOL_RESOURCE",
    "audited",
    "create_tool",
    "discover_or_fail",
    "get_tool_out",
    "list_tool_page",
    "list_tool_references",
    "require_tool",
    "test_connection",
    "tool_changed_payload",
    "tool_target",
]

TOOL_RESOURCE = ResourceType.TOOL.value
REGISTER_ACTION = "toolhub.tool.register"
TOOL_CHANGED_TOPIC = "toolhub.tool.changed"
CREATE_SCOPE = "toolhub.tool.create"
UNIQUE_NAME_CONSTRAINT = "uq_installed_tool_name"
# 失败审计记哪些：业务规则拒绝和连不上服务；404、412、428 不记，403 由守卫记
AUDITED_FAILURES = frozenset({HTTPStatus.BAD_REQUEST, HTTPStatus.CONFLICT, HTTPStatus.BAD_GATEWAY})


def tool_target(tool: InstalledToolTable) -> AuditTarget:
    return AuditTarget(TOOL_RESOURCE, tool.id, tool.name)


def tool_changed_payload(tool: InstalledToolTable) -> dict[str, Any]:
    return {"tool_id": tool.id, "status": tool.status, "version": tool.version}


@asynccontextmanager
async def audited(ctx: AdminContext, event: AuditEvent) -> AsyncIterator[None]:
    """400、409、502 记一条该动作的失败审计：独立事务写入，请求随后回滚也不丢。"""
    try:
        yield
    except AppError as exc:
        if exc.status_code in AUDITED_FAILURES:
            await record_rejection(ctx.audit, event, error_code=exc.code)
        raise


async def require_tool(ctx: AdminContext, tool_id: str) -> InstalledToolTable:
    tool = await get_tool(ctx.session, tool_id)
    if tool is None:
        raise tool_not_found()
    return tool


async def discover_or_fail(
    ctx: AdminContext,
    connection: Connection,
    *,
    exclude_id: str | None,
    target: CheckedTarget | None = None,
) -> Discovery:
    """校验地址（已校验过的传 target）、建连取列表；地址不合规 400，连不上 502（detail 已脱敏）。"""
    if target is None:
        target = await check_url(connection.url, ctx.settings)
    names = await list_other_tool_names(ctx.session, exclude_id=exclude_id)
    try:
        return await discover(connection, ctx.settings, target=target, tool_names=names)
    except DiscoveryError as exc:
        raise mcp_connect_failed(str(exc)) from None


# ---------------------------------------------------------------- 读


async def list_tool_page(
    ctx: AdminContext,
    filters: ToolFilters,
    *,
    usable_only: bool,
    cursor: str | None,
    limit: int,
) -> CursorPage[ToolListItem] | CursorPage[ToolUsableItem]:
    """usable_only 时只列有「使用」的，每项不含服务地址；否则是管理列表（要 tool.read）。"""
    action = "use" if usable_only else None
    scope = visible_scope(ctx.principal, ResourceType.TOOL, action=action)
    page = await list_tools(ctx.session, scope, filters, cursor=cursor, limit=limit)
    if usable_only:
        return CursorPage[ToolUsableItem](
            items=await tool_usable_items(ctx, page.rows),
            next_cursor=page.next_cursor,
            has_more=page.has_more,
            total=page.total,
            total_capped=page.total_capped,
        )
    return CursorPage[ToolListItem](
        items=await tool_list_items(ctx, page.rows),
        next_cursor=page.next_cursor,
        has_more=page.has_more,
        total=page.total,
        total_capped=page.total_capped,
    )


async def get_tool_out(ctx: AdminContext, tool_id: str) -> ToolOut:
    return await tool_out(ctx, await require_tool(ctx, tool_id))


async def list_tool_references(ctx: AdminContext, tool_id: str) -> list[ToolReferenceOut]:
    """每个绑定一行；被当前线上版本引用的带版本号，智能体名称取引用里的，没有再问引用源。"""
    tool = await require_tool(ctx, tool_id)
    bindings = await list_tool_bindings(ctx.session, tool.id)
    if not bindings:
        return []
    references = await find_references(ctx, binding_ids=[row.id for row in bindings])
    used = {ref.target_id: ref for ref in references if ref.kind == "binding"}
    agent_ids = sorted({str(row.agent_id) for row in bindings})
    names = await ctx.references.agent_names(ctx.session, agent_ids)
    rows: list[ToolReferenceOut] = []
    for binding in bindings:
        ref = used.get(binding.id)
        agent_id = str(binding.agent_id)
        rows.append(
            ToolReferenceOut(
                agent_id=agent_id,
                agent_name=ref.agent_name if ref is not None else names.get(agent_id),
                binding_id=binding.id,
                alias=binding.alias,
                in_use=ref is not None,
                version=ref.version if ref is not None else None,
            )
        )
    return rows


# ---------------------------------------------------------------- 连接测试与注册


async def test_connection(ctx: AdminContext, data: ConnectionTestIn) -> ConnectionTestOut:
    """不落库；整体超时 15 秒（3.3）。"""
    connection = connection_from_input(data.server_url, data.auth)
    discovery = await discover_or_fail(ctx, connection, exclude_id=None)
    facts = discovery.facts
    return connection_test_out(facts.protocol_version, facts.server_info, discovery.listing)


def _register_summary(
    tool: InstalledToolTable, rows: list[Any], default_grant: dict[str, Any]
) -> dict[str, Any]:
    return {
        "name": tool.name,
        "server_origin": tool.server_origin,
        "auth_kind": tool.auth_kind,
        "credential_mode": tool.credential_mode,
        "operation_count": len(rows),
        "enabled_operations": sorted(row.name for row in rows if row.enabled),
        "side_effect_operations": sorted(row.name for row in rows if row.side_effect),
        "pending_operations": sorted(row.name for row in rows if row.approved_hash is None),
        "default_grant": default_grant,
    }


def _new_tool(ctx: AdminContext, data: ToolCreateIn, tool_id: str) -> InstalledToolTable:
    return InstalledToolTable(
        id=tool_id,
        name=data.name,
        description=data.description,
        type=ToolType.MCP.value,
        source=ToolSource.MANUAL.value,
        status=ToolStatus.ENABLED.value,
        credential_mode=data.credential_mode.value,
        timeout_ms=data.timeout_ms,
        created_by=ctx.principal.user_id,
    )


async def _register(ctx: AdminContext, data: ToolCreateIn) -> ToolOut:
    cipher = ctx.require_cipher()
    connection = connection_from_input(data.server_url, data.auth)
    if data.credential_mode is CredentialMode.PER_BINDING and connection.auth_kind is AuthKind.NONE:
        raise credential_mode_mismatch("认证方式是 none 的工具只能用 shared")
    target = await check_url(connection.url, ctx.settings)  # 地址不合规先于查库
    if await is_name_taken(ctx.session, data.name):
        raise tool_name_duplicate()
    discovery = await discover_or_fail(ctx, connection, exclude_id=None, target=target)
    now = utcnow()
    tool = _new_tool(ctx, data, new_prefixed_id(TOOL_ID_PREFIX))
    columns = encrypt_connection(connection, cipher, tool.id, origin=discovery.target.origin)
    store_connection(tool, columns)
    apply_success(tool, discovery.facts, discovery.listing, now=now, settings=ctx.settings)
    choices = {
        choice.name: OperationChoice(choice.definition_hash, choice.enabled, choice.side_effect)
        for choice in data.operations
    }
    actor = ctx.principal.user_id
    rows = [
        new_operation_row(tool.id, op, now=now, choice=choices.get(op.name), approved_by=actor)
        for op in discovery.listing.operations
    ]
    add_tool(ctx.session, tool, rows)
    try:
        await ctx.session.flush()
    except IntegrityError as exc:
        if UNIQUE_NAME_CONSTRAINT in str(exc.orig):
            raise tool_name_duplicate() from None
        raise
    default_grant = await grant_everyone_use(ctx.session, tool.id, granted_by=actor)
    summary = _register_summary(tool, rows, default_grant)
    await ctx.audit.record(toolhub_event(ctx, REGISTER_ACTION, tool_target(tool), summary))
    await ctx.stores.enqueue_event(TOOL_CHANGED_TOPIC, tool_changed_payload(tool))
    return await tool_out(ctx, tool)


async def create_tool(
    ctx: AdminContext, data: ToolCreateIn, *, idempotency_key: str | None
) -> ToolOut:
    target = AuditTarget(TOOL_RESOURCE, None, data.name)
    event = toolhub_event(ctx, REGISTER_ACTION, target, {"name": data.name})
    async with audited(ctx, event):
        return await create_once(
            ctx,
            scope=CREATE_SCOPE,
            key=idempotency_key,
            payload=data,
            create=lambda: _register(ctx, data),
            model=ToolOut,
        )
