"""条件分支的执行器（docs/design/agent-v1.md 第 2.7、16 节）：按顺序判断，第一个成立的走它的出口。

都不成立走 else。条件是结构化比较，不会失败：类型由发布校验保证，运行时对不上就按不成立算。
"""

from __future__ import annotations

from app.agent.dsl import HANDLE_ELSE, IfElseNode
from app.runtime.engine.context import NodeContext, NodeOutcome, NonPausingExecutor, PlannedNode
from app.runtime.engine.plan import node_of
from app.runtime.engine.render import evaluate_condition


class IfElseExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        chosen = HANDLE_ELSE
        for case in node_of(node, IfElseNode).config.cases:
            if evaluate_condition(case.condition, ctx.resolve):
                chosen = case.id
                break
        return NodeOutcome(status="succeeded", handles=(chosen,), detail={"case": chosen})
