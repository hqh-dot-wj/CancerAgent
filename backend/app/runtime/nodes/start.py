"""开始节点的执行器（docs/design/agent-v1.md 第 16 节）：输入写进变量池。

输入在初始化变量池时已经放进 start 命名空间（创建运行时校验过，没填的用默认值）。
这里把它们原样作为输出交回引擎：步骤里能看到这次运行的输入，类型也按声明再查一遍。
"""

from __future__ import annotations

from app.agent.dsl import NS_START, Ref
from app.runtime.engine.context import NodeContext, NodeOutcome, NonPausingExecutor, PlannedNode


class StartExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        outputs = {decl.name: ctx.resolve(Ref(ref=(NS_START, decl.name))) for decl in node.outputs}
        return NodeOutcome(status="succeeded", outputs=outputs)
