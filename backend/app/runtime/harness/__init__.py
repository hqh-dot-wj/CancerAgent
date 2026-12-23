"""运行框架：智能体节点按配置里的版本号选实现（docs/design/agent-v1.md 第 15 节）。

版本号就是智能体节点的 config.harness。agent-loop/1 是 M2 的；agent-loop/2 从它复制出来，
加上技能（store-v1.md 10.3），技能节点固定用它。上线以后行为不再改动：要改就新增版本，
在这里登记，已发布的版本仍按自己的版本跑。
暂停中的智能体节点也按它自己的版本恢复：resume_data 的结构跟着版本走。

同包的公共部分，调模型和检索的节点都用：
- prompting：消息的组装顺序、资料区和工具结果的标记、历史截断；
- calls：请求组装、计量归属、流式转发、用量累计、网关错误到运行错误码的对照；
- structured：按字段声明生成 JSON Schema，在本地校验模型的输出；
- references：检索、引用和资料区条目；
- tools、loop_state：智能体节点的函数列表、一轮回复里的工具调用，暂停时交出的循环状态；
- skills、skill_turn：绑定的技能和给模型的三个函数，一轮回复里的技能调用。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Protocol

from app.agent.dsl import AGENT_HARNESS, SKILL_HARNESS
from app.runtime.engine.context import NodeContext, NodeOutcome, PlannedNode, ResumeInput
from app.runtime.harness.agent_loop_v1 import AgentLoopV1
from app.runtime.harness.agent_loop_v2 import AgentLoopV2

__all__ = ["HARNESSES", "AgentHarnessRunner", "AgentLoopV1", "AgentLoopV2", "harness_for"]


class AgentHarnessRunner(Protocol):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome: ...

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resumed: ResumeInput
    ) -> NodeOutcome: ...


HARNESSES: Mapping[str, AgentHarnessRunner] = MappingProxyType(
    {AGENT_HARNESS: AgentLoopV1(), SKILL_HARNESS: AgentLoopV2()}
)


def harness_for(version: str) -> AgentHarnessRunner:
    """快照里的版本当前代码不认识，说明快照来自更新的平台版本，是程序错误。"""
    try:
        return HARNESSES[version]
    except KeyError:
        raise RuntimeError(f"不认识的运行框架版本：{version}") from None
