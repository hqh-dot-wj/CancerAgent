"""结束节点的执行器（docs/design/agent-v1.md 第 16 节）：收集 outputs，作为任务型运行的结果。

输出的类型就是所引用变量的类型，不另外检查。结束节点没有出口。
"""

from __future__ import annotations

from app.agent.dsl import EndNode
from app.runtime.engine.context import NodeContext, NodeOutcome, NonPausingExecutor, PlannedNode
from app.runtime.engine.plan import node_of


class EndExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        outputs = {
            item.name: ctx.resolve(item.value)
            for item in node_of(node, EndNode).config.outputs
            if item.name and item.value is not None
        }
        return NodeOutcome(status="succeeded", outputs=outputs, handles=())
