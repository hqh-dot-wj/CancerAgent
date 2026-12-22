"""变量赋值的执行器（docs/design/agent-v1.md 第 3.2、16 节）：写进会话变量的暂存区。

暂存区就是变量池的 conv 命名空间：下游读到新值，运行成功时引擎才把它写回会话，失败不写回。
- set：写入值；
- append：数组末尾加一个元素（发布校验保证值是元素类型），值是 null 时不加：数组里不能有 null；
- clear：清成同类型的空值（数组 []、字符串 ""、对象 {}，其余 null），清完 empty 条件成立。
类型不符由 ctx.assign_conversation 报 OUTPUT_INVALID，节点失败；步骤里留下失败前已经赋的值。
"""

from __future__ import annotations

from typing import Any

from app.agent.dsl import NS_CONV, Ref, VariableAssignerNode, VariableAssignment
from app.runtime.engine.context import (
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    NonPausingExecutor,
    PlannedNode,
    failed,
)
from app.runtime.engine.plan import node_of
from app.runtime.enums import RunErrorCode


class VariableAssignerExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        assigned: list[dict[str, Any]] = []
        try:
            for item in node_of(node, VariableAssignerNode).config.items:
                if item.variable is None:
                    continue
                value = _new_value(item, item.variable, ctx)
                ctx.assign_conversation(item.variable, value)
                assigned.append({"variable": item.variable, "op": item.op, "value": value})
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message, detail={"assigned": assigned})
        return NodeOutcome(status="succeeded", detail={"assigned": assigned})


def _new_value(item: VariableAssignment, name: str, ctx: NodeContext) -> Any:
    current = ctx.resolve(Ref(ref=(NS_CONV, name)))
    if item.op == "clear":
        return _cleared(current)
    value = None if item.value is None else ctx.resolve(item.value)
    if item.op == "set":
        return value
    return _appended(name, current, value)


def _cleared(current: Any) -> Any:
    if isinstance(current, list):
        return []
    if isinstance(current, str):
        return ""
    if isinstance(current, dict):
        return {}
    return None


def _appended(name: str, current: Any, value: Any) -> list[Any]:
    items = [] if current is None else current
    if not isinstance(items, list):
        message = f"会话变量 {name} 不是数组，不能追加"
        raise NodeExecutionError(RunErrorCode.OUTPUT_INVALID, message)
    return items if value is None else [*items, value]
