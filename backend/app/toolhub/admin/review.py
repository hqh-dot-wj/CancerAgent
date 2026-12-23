"""操作的列表、复核与开关（docs/design/toolhub-v1.md 第 3.5、3.6、9.2、10、11 节）。

- 可调用的操作：工具启用、操作复核通过而且启用着（2.7 的前两条），字段取自复核过的定义；
- 复核：definition_hash 必须等于锁住操作行之后读到的 current_hash，否则 409 OPERATION_CHANGED。
  已从服务上移除的操作也报这个错：服务上已经没有它，复核通过也调不了；
- 改开关、复核都只在值真的变了时记审计、写 outbox。停用操作不阻止（11：草稿和发布校验报
  TOOL_DISABLED，线上报 TOOL_UNAVAILABLE，启用后马上恢复），审计里记会受影响的智能体数；
- 函数工具的操作随发布、回滚整行改写（executor-v1.md 10.1），从仓库装的随安装、换版本改写
  （store-v1.md 7.1），都不走这里的复核和改开关：409 TOOL_TYPE_MISMATCH。副作用在草稿里改、由包的
  清单定，停用就停用工具。

审计记在工具上：toolhub.operation.update、toolhub.operation.approve。
"""

from __future__ import annotations

from typing import Any

from app.core.utils import utcnow
from app.toolhub.admin.context import (
    AdminContext,
    AuditTarget,
    find_references,
    record_change,
    rejections_audited,
    toolhub_event,
)
from app.toolhub.admin.operation_views import (
    catalog_out,
    detail_out,
    tool_operation_out,
)
from app.toolhub.enums import (
    ReviewStatus,
    SideEffectSource,
    ToolSource,
    ToolStatus,
    ToolType,
)
from app.toolhub.errors import (
    operation_changed,
    tool_not_found,
    tool_operation_not_found,
    tool_type_mismatch,
)
from app.toolhub.schemas.operations import (
    CatalogOperationOut,
    OperationApproveIn,
    OperationDetailOut,
    OperationUpdateIn,
    ToolOperationOut,
)
from app.toolhub.tables import InstalledToolTable, ToolOperationTable

__all__ = [
    "OPERATIONS_CHANGED_TOPIC",
    "approve_operation",
    "get_operation_detail",
    "list_callable_operations",
    "list_catalog",
    "update_operation",
]

OPERATIONS_CHANGED_TOPIC = "toolhub.operations.changed"
UPDATE_ACTION = "toolhub.operation.update"
APPROVE_ACTION = "toolhub.operation.approve"
TOOL_RESOURCE = "tool"
_FUNCTION_OPERATION = "函数工具的操作随发布生效：副作用在草稿里改，停用请停用工具"
_PACKAGE_OPERATION = "从仓库装的工具，操作随版本生效：副作用由包的清单定，停用请停用工具"


def _tool_target(tool: InstalledToolTable) -> AuditTarget:
    return AuditTarget(TOOL_RESOURCE, tool.id, tool.name)


async def _tool_of(ctx: AdminContext, tool_id: str) -> InstalledToolTable:
    tool = await ctx.stores.operations.get_tool(tool_id)
    if tool is None:
        raise tool_not_found()
    return tool


async def _locked(
    ctx: AdminContext, tool_id: str, name: str
) -> tuple[InstalledToolTable, ToolOperationTable]:
    """改开关、复核前锁住操作行；只有 MCP 工具的操作在这里改。"""
    tool = await _tool_of(ctx, tool_id)
    if tool.source == ToolSource.STORE:
        raise tool_type_mismatch(_PACKAGE_OPERATION)
    if tool.type != ToolType.MCP:
        raise tool_type_mismatch(_FUNCTION_OPERATION)
    row = await ctx.stores.operations.lock_operation(tool.id, name)
    if row is None:
        raise tool_operation_not_found()
    return tool, row


def _changed_payload(tool: InstalledToolTable, row: ToolOperationTable) -> dict[str, Any]:
    return {
        "tool_id": tool.id,
        "operations": [{"name": row.name, "review_status": row.review_status}],
    }


async def list_callable_operations(ctx: AdminContext, tool_id: str) -> list[ToolOperationOut]:
    """工具停用、吊销时为空；按服务返回的顺序。"""
    tool = await _tool_of(ctx, tool_id)
    if tool.status != ToolStatus.ENABLED:
        return []
    rows = await ctx.stores.operations.list_operations([tool.id])
    return [
        tool_operation_out(row, tool)
        for row in rows
        if row.review_status == ReviewStatus.APPROVED and row.enabled
    ]


async def list_catalog(ctx: AdminContext, tool_id: str) -> list[CatalogOperationOut]:
    tool = await _tool_of(ctx, tool_id)
    rows = await ctx.stores.operations.list_operations([tool.id])
    return [catalog_out(row, tool) for row in rows]


async def get_operation_detail(ctx: AdminContext, tool_id: str, name: str) -> OperationDetailOut:
    tool = await _tool_of(ctx, tool_id)
    rows = await ctx.stores.operations.list_operations([tool.id])
    row = next((item for item in rows if item.name == name), None)
    if row is None:
        raise tool_operation_not_found()
    return detail_out(row)


async def _affected_agents(ctx: AdminContext, tool: InstalledToolTable, operation: str) -> int:
    """当前线上版本用到这个操作的智能体数：工具节点用到它的，和智能体节点整体使用的。"""
    binding_ids = await ctx.stores.bindings.list_binding_ids_with_operation(tool.id, operation)
    if not binding_ids:
        return 0
    references = await find_references(ctx, binding_ids=binding_ids)
    return len(
        {
            ref.agent_id
            for ref in references
            if ref.operations is None or operation in ref.operations
        }
    )


def _apply_update(row: ToolOperationTable, data: OperationUpdateIn) -> dict[str, dict[str, Any]]:
    """只改真的变了的字段，返回 {字段: {old, new}}。"""
    changes: dict[str, dict[str, Any]] = {}
    if data.enabled is not None and data.enabled != row.enabled:
        changes["enabled"] = {"old": row.enabled, "new": data.enabled}
        row.enabled = data.enabled
    if data.side_effect is not None and data.side_effect != row.side_effect:
        changes["side_effect"] = {"old": row.side_effect, "new": data.side_effect}
        row.side_effect = data.side_effect
        row.side_effect_source = SideEffectSource.ADMIN.value
    return changes


async def update_operation(
    ctx: AdminContext, tool_id: str, name: str, data: OperationUpdateIn
) -> CatalogOperationOut:
    """改副作用或启停；改了副作用以后 side_effect_source 变成 admin（3.6）。"""
    tool, row = await _locked(ctx, tool_id, name)
    changes = _apply_update(row, data)
    if not changes:
        return catalog_out(row, tool)
    await ctx.stores.flush()
    summary: dict[str, Any] = {"operation": row.name, "changes": changes}
    if changes.get("enabled", {}).get("new") is False:
        summary["affected_agents"] = await _affected_agents(ctx, tool, row.name)
    event = toolhub_event(ctx, UPDATE_ACTION, _tool_target(tool), summary)
    await record_change(
        ctx, event, topic=OPERATIONS_CHANGED_TOPIC, payload=_changed_payload(tool, row)
    )
    return catalog_out(row, tool)


def _approve(ctx: AdminContext, row: ToolOperationTable, data: OperationApproveIn) -> None:
    if row.side_effect != data.side_effect:
        row.side_effect = data.side_effect
        row.side_effect_source = SideEffectSource.ADMIN.value
    row.approved_definition = dict(row.current_definition)
    row.approved_hash = row.current_hash
    row.review_status = ReviewStatus.APPROVED.value
    row.enabled = data.enabled
    row.approved_by = ctx.principal.user_id
    row.approved_at = utcnow()


async def approve_operation(
    ctx: AdminContext, tool_id: str, name: str, data: OperationApproveIn
) -> CatalogOperationOut:
    """通过后已复核定义换成当前定义，状态改成 approved（3.5）；已复核的可以再复核一次。"""
    tool, row = await _locked(ctx, tool_id, name)
    summary = {
        "operation": row.name,
        "old_hash": row.approved_hash,
        "new_hash": row.current_hash,
        "side_effect": data.side_effect,
        "enabled": data.enabled,
    }
    event = toolhub_event(ctx, APPROVE_ACTION, _tool_target(tool), summary)
    async with rejections_audited(ctx, event):
        stale = data.definition_hash != row.current_hash
        if stale or row.review_status == ReviewStatus.REMOVED:
            raise operation_changed()
    _approve(ctx, row, data)
    await ctx.stores.flush()
    await record_change(
        ctx, event, topic=OPERATIONS_CHANGED_TOPIC, payload=_changed_payload(tool, row)
    )
    return catalog_out(row, tool)
