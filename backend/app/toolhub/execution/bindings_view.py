"""describe_bindings、check_bindings 的组装（docs/design/toolhub-v1.md 8.2、8.3，归 B2）。

纯函数，不读库：输入是仓储取回的行（rows.py）和发布人对各工具的动作集合。和绑定接口（画布）用
同一套函数，画布看到的和交给模型的一致：

- 描述：只列可调用的操作（availability.py，判断同 admin/binding_rules.py），顺序同画布
  （ordered_operations）；字段都取自 approved_definition，标题、描述、输出 schema 用
  admin/operation_views.py 的函数，描述再截到 8000 个字符；requires_confirmation 和调用时的把关
  是同一个判断（needs_confirmation）；timeout_ms 是工具的单次调用上限；tool_name 是工具的显示名；
- 问题：按 8.3 的表逐项查，命中第一条就记，不再往下查。refs 里重复的只查一次，顺序照旧。

函数工具（executor-v1.md 10.4）不用另写：它的操作也是 tool_operation 的行，字段同样取自
approved_definition；能不能调用多出的两条（发布过、必填配置都有值）在 binding_issue 里。

技能（store-v1.md 10.2）整体绑定，绑定里没有操作的行：描述是空元组，脚本不直接当函数交给模型；按绑定
整体查时，不要求有可调用的操作，没有脚本的技能也能绑。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.iam.permissions import ResourceType
from app.iam.resources import ResourceRef
from app.toolhub.admin.binding_rules import ordered_operations
from app.toolhub.admin.operation_views import (
    display_title,
    input_schema_of,
    model_description,
    output_schema_of,
)
from app.toolhub.enums import ToolhubIssueCode, ToolType
from app.toolhub.execution.availability import (
    TOOL_STATUS_ISSUES,
    binding_issue,
    is_callable,
    needs_confirmation,
    operation_issue,
)
from app.toolhub.execution.rows import BoundOperation, BoundTool
from app.toolhub.service import BindingIssue, OperationDescriptor

__all__ = [
    "DESCRIPTION_MAX_CHARS",
    "USE_ACTION",
    "BindingFacts",
    "binding_issues",
    "describe",
    "descriptor",
    "permission_refs",
]

DESCRIPTION_MAX_CHARS = 8000
USE_ACTION = "use"

Issue = ToolhubIssueCode


def descriptor(bound: BoundTool, bound_op: BoundOperation) -> OperationDescriptor | None:
    """一项可调用的操作；不可调用（2.7）时为 None。"""
    definition = bound_op.definition
    if definition is None or not is_callable(bound, bound_op):
        return None
    approved = definition.approved_definition
    if approved is None:  # 复核通过的一定有（approved_pair 约束），这里只为收窄类型
        return None
    return OperationDescriptor(
        binding_id=bound.binding.id,
        operation=bound_op.operation,
        function_name=bound_op.function_name,
        title=display_title(approved, bound_op.operation),
        description=model_description(approved)[:DESCRIPTION_MAX_CHARS],
        input_schema=input_schema_of(approved),
        output_schema=output_schema_of(approved),
        side_effect=definition.side_effect,
        requires_confirmation=needs_confirmation(bound.binding, definition),
        timeout_ms=bound.tool.timeout_ms,
        tool_name=bound.tool.name,
    )


def describe(
    bound_tools: Sequence[BoundTool], operations: Sequence[BoundOperation]
) -> dict[str, tuple[OperationDescriptor, ...]]:
    """{binding_id: 可调用的操作}；属于这个智能体的绑定都在里面，一个都不能调用时是空元组。"""
    by_id = {bound.binding.id: bound for bound in bound_tools}
    grouped: dict[str, dict[str, BoundOperation]] = {binding_id: {} for binding_id in by_id}
    for bound_op in operations:
        if bound_op.binding_id in grouped:
            grouped[bound_op.binding_id][bound_op.operation] = bound_op
    return {binding_id: _described(by_id[binding_id], ops) for binding_id, ops in grouped.items()}


def _described(
    bound: BoundTool, operations: Mapping[str, BoundOperation]
) -> tuple[OperationDescriptor, ...]:
    """一个绑定的描述，按画布的顺序（工具里的 position）；技能的是空元组。"""
    if bound.tool.type == ToolType.SKILL:
        return ()
    rows = {name: op.definition for name, op in operations.items() if op.definition is not None}
    items = (descriptor(bound, operations[name]) for name in ordered_operations(operations, rows))
    return tuple(item for item in items if item is not None)


@dataclass(frozen=True, slots=True)
class BindingFacts:
    """check_bindings 查表要用的事实：绑定、操作、发布人对各工具的动作。"""

    bound: Mapping[str, BoundTool]
    operations: Mapping[tuple[str, str], BoundOperation]
    actions: Mapping[str, frozenset[str]]

    def usable(self, bound: BoundTool) -> bool:
        """绑定整体能用：技能，或者至少有一个可调用的操作。"""
        return bound.tool.type == ToolType.SKILL or any(
            owner == bound.binding.id and is_callable(bound, bound_op)
            for (owner, _), bound_op in self.operations.items()
        )


def permission_refs(bound_tools: Sequence[BoundTool]) -> list[ResourceRef]:
    """要查使用权的工具：吊销、停用的不用查（先报那两个）。"""
    refs = {
        bound.tool.id: ResourceRef(
            ResourceType.TOOL, bound.tool.id, owner_id=None, name=bound.tool.name
        )
        for bound in bound_tools
        if binding_issue(bound) not in TOOL_STATUS_ISSUES
    }
    return list(refs.values())


def _issue(facts: BindingFacts, binding_id: str, operation: str | None) -> Issue | None:
    bound = facts.bound.get(binding_id)
    if bound is None:
        return Issue.TOOL_BINDING_NOT_FOUND
    found = binding_issue(bound)
    if found in TOOL_STATUS_ISSUES:
        return found
    if USE_ACTION not in facts.actions.get(bound.tool.id, frozenset()):
        return Issue.TOOL_NOT_USABLE
    if found is not None:
        return found
    if operation is not None:
        return operation_issue(facts.operations.get((binding_id, operation)))
    return None if facts.usable(bound) else Issue.TOOL_OPERATION_NOT_FOUND


def binding_issues(
    refs: Sequence[tuple[str, str | None]], facts: BindingFacts
) -> list[BindingIssue]:
    issues: list[BindingIssue] = []
    for binding_id, operation in dict.fromkeys(refs):
        code = _issue(facts, binding_id, operation)
        if code is not None:
            issues.append(BindingIssue(binding_id=binding_id, operation=operation, code=code.value))
    return issues
