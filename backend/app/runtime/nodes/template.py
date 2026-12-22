"""模板节点的执行器（docs/design/agent-v1.md 第 16 节）：渲染，输出 output。

不会失败：结果超长时由 NodeContext.render 截断，并在步骤里记一条警告。
"""

from __future__ import annotations

from app.agent.dsl import TemplateNode
from app.runtime.engine.context import NodeContext, NodeOutcome, NonPausingExecutor, PlannedNode
from app.runtime.engine.plan import node_of

TEMPLATE_OUTPUT = "output"


class TemplateExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        text = ctx.render(node_of(node, TemplateNode).config.template)
        return NodeOutcome(status="succeeded", outputs={TEMPLATE_OUTPUT: text})
