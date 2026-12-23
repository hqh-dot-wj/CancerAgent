"""绑定启用哪些操作（docs/design/toolhub-v1.md 第 7 节，store-v1.md 7.6、10.2）。

- MCP 工具、函数工具逐个选，至少一个（400 TOOL_OPERATIONS_REQUIRED），选了的写成
  tool_binding_operation 行，函数名在启用时定下，之后不变；
- 技能整体绑定，不逐个选脚本（带了 409 TOOL_TYPE_MISMATCH）：不写 tool_binding_operation 行，换了
  版本以后新的脚本直接能用。响应里的脚本是按当前版本现拼的（skill_links），函数名都是
  run_skill_script。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from app.core.utils import utcnow
from app.toolhub.admin.binding_rules import BindingView, not_callable, ordered_operations
from app.toolhub.admin.context import AdminContext, find_references
from app.toolhub.admin.function_names import assign_function_names
from app.toolhub.enums import ReviewStatus, ToolStatus, ToolType
from app.toolhub.errors import (
    tool_binding_in_use,
    tool_disabled,
    tool_operation_not_callable,
    tool_operations_required,
    tool_type_mismatch,
)
from app.toolhub.skills.names import RUN_SKILL_SCRIPT
from app.toolhub.tables import (
    InstalledToolTable,
    ToolBindingOperationTable,
    ToolBindingTable,
    ToolOperationTable,
)

__all__ = [
    "OperationsPlan",
    "apply_operations",
    "check_selection",
    "chosen_links",
    "new_links",
    "operations_by_name",
    "operations_plan",
    "skill_links",
]

_BOUND_AS_A_WHOLE = "技能整体绑定，不逐个选脚本"


@dataclass(frozen=True, slots=True)
class OperationsPlan:
    added: list[str]
    removed: list[str]


async def operations_by_name(ctx: AdminContext, tool_id: str) -> dict[str, ToolOperationTable]:
    rows = await ctx.stores.operations.list_operations([tool_id])
    return {row.name: row for row in rows}


# ---------------------------------------------------------------- 绑定的操作行


def new_links(
    binding: ToolBindingTable, names: Mapping[str, str], now: datetime
) -> list[ToolBindingOperationTable]:
    """names 是操作名 → 函数名。"""
    return [
        ToolBindingOperationTable(
            binding_id=binding.id,
            operation=operation,
            agent_id=binding.agent_id,
            function_name=function_name,
            created_at=now,
        )
        for operation, function_name in names.items()
    ]


def skill_links(
    binding: ToolBindingTable, operations: Iterable[ToolOperationTable]
) -> list[ToolBindingOperationTable]:
    """技能当前版本的全部脚本，只用来组响应，不入库；当前版本里没有的（已移除）不列。"""
    names = [row.name for row in operations if row.review_status != ReviewStatus.REMOVED]
    return new_links(binding, dict.fromkeys(names, RUN_SKILL_SCRIPT), binding.created_at)


def chosen_links(view: BindingView) -> Sequence[ToolBindingOperationTable]:
    """绑定里选定的操作，审计用；技能没有选定的。"""
    return [] if view.tool.type == ToolType.SKILL else view.links


# ---------------------------------------------------------------- 选操作


def check_selection(
    tool: InstalledToolTable, wanted: Sequence[str], operations: Mapping[str, ToolOperationTable]
) -> None:
    """新建时选的操作都要能调用。"""
    _check_shape(tool, wanted)
    bad = not_callable(wanted, operations)
    if bad:
        raise tool_operation_not_callable(bad)


def _check_shape(tool: InstalledToolTable, wanted: Sequence[str]) -> None:
    if tool.type == ToolType.SKILL:
        if wanted:
            raise tool_type_mismatch(_BOUND_AS_A_WHOLE)
    elif not wanted:
        raise tool_operations_required()


async def _check_removable(
    ctx: AdminContext, binding: ToolBindingTable, removed: list[str]
) -> None:
    """线上版本的工具节点还在用的操作不能去掉；只被智能体节点整体使用的照样允许（7.1）。"""
    references = await find_references(ctx, binding_ids=[binding.id])
    gone = set(removed)
    blocking = [
        ref
        for ref in references
        if ref.operations is not None and gone.intersection(ref.operations)
    ]
    if blocking:
        raise tool_binding_in_use(blocking)


async def operations_plan(
    ctx: AdminContext, view: BindingView, wanted: Sequence[str] | None
) -> OperationsPlan:
    """修改时增减哪些；wanted 为空值（没传）时不改。只有新加的要能调用。"""
    if wanted is None:
        return OperationsPlan(added=[], removed=[])
    _check_shape(view.tool, wanted)
    current = {link.operation for link in chosen_links(view)}
    added = ordered_operations([name for name in wanted if name not in current], view.operations)
    removed = sorted(current.difference(wanted))
    if added and view.tool.status != ToolStatus.ENABLED:
        raise tool_disabled()
    bad = not_callable(added, view.operations)
    if bad:
        raise tool_operation_not_callable(bad)
    if removed:
        await _check_removable(ctx, view.binding, removed)
    return OperationsPlan(added=added, removed=removed)


async def apply_operations(
    ctx: AdminContext, view: BindingView, plan: OperationsPlan
) -> list[ToolBindingOperationTable]:
    """先删后加，返回改完以后的。taken 在删之前取：这次去掉的函数名不在同一次修改里给别的操作用。"""
    if not plan.added and not plan.removed:
        return list(view.links)
    binding = view.binding
    bindings = ctx.stores.bindings
    taken = await bindings.list_function_names(binding.agent_id)
    await bindings.remove_operations(binding.id, plan.removed)
    names = assign_function_names(binding.alias, binding.id, plan.added, taken)
    added = new_links(binding, names, utcnow())
    if added:
        await bindings.add_operations(added)
    gone = set(plan.removed)
    return [link for link in view.links if link.operation not in gone] + added
