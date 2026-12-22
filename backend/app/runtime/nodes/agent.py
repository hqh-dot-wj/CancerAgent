"""智能体节点的执行器（docs/design/agent-v1.md 第 15、16 节）。

具体怎么跑由运行框架决定：按配置里的 harness 版本号选实现，见 app/runtime/harness。
绑了需要确认的工具时会暂停（M2.3），恢复也交给同一个版本的运行框架。
"""

from __future__ import annotations

from app.agent.dsl import AgentConfig
from app.runtime.engine.context import NodeContext, NodeOutcome, PlannedNode, ResumeInput
from app.runtime.harness import harness_for
from app.runtime.harness.calls import node_config


class AgentExecutor:
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_config(node, AgentConfig)
        return await harness_for(config.harness).run(node, ctx)

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resumed: ResumeInput
    ) -> NodeOutcome:
        config = node_config(node, AgentConfig)
        return await harness_for(config.harness).resume(node, ctx, resumed)
