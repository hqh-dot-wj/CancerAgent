"""智能体节点的执行器（docs/design/agent-v1.md 第 15、16 节）。

具体怎么跑由运行框架决定：按配置里的 harness 版本号选实现，见 app/runtime/harness。
M2.1 不会暂停；M2.3 等工具确认时改为实现 resume。
"""

from __future__ import annotations

from app.agent.dsl import AgentConfig
from app.runtime.engine.context import NodeContext, NodeOutcome, NonPausingExecutor, PlannedNode
from app.runtime.harness import harness_for
from app.runtime.harness.calls import node_config


class AgentExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_config(node, AgentConfig)
        return await harness_for(config.harness).run(node, ctx)
