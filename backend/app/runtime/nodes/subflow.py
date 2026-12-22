"""子流程节点的执行器（docs/design/agent-v1.md 第 3.4、28.5 节）。

- 输入：按配置逐个 ctx.resolve，引用取到 null（被跳过的节点）时不传；常量 null 照传，由子运行按
  开始节点的声明校验。对话型目标的配置只有 query（发布校验管），传过去就是 {"query": …}。
- 调用：ctx.call_agent(AgentCall(节点 id, 输入))，调用点就是节点 id，按它取快照里锁定的版本；
  子运行在当前进程里跑完（engine/children.py）。还没建子运行就失败的（调用点、目标、输入不对）
  按 SUBFLOW_FAILED 失败。
- 用量：子运行的用量经 ctx.charge_tokens 计入这个步骤和整次运行，超了整次运行的 token 上限按
  TOKEN_LIMIT_EXCEEDED 失败。
- 输出：按 output_fields 从子运行的结果里取（任务型是结束节点的输出，对话型是 {"text": 回答}），
  没有的为 null。
- 失败：子运行失败、被取消时节点按 SUBFLOW_FAILED 失败，说明里带子运行的错误码和说明。
  detail.child_run_id 记子运行，成功、失败都有；重试、默认值、失败分支由引擎按错误策略处理。
"""

from __future__ import annotations

from typing import Any

from app.agent.dsl import Ref, SubflowConfig
from app.runtime.engine.context import (
    AgentCall,
    AgentCallResult,
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    NonPausingExecutor,
    PlannedNode,
    failed,
)
from app.runtime.enums import RunErrorCode
from app.runtime.harness.calls import node_config

__all__ = ["CHILD_RUN_KEY", "SubflowExecutor", "child_failure"]

# 步骤详情里记子运行的键（第 28.5 节）
CHILD_RUN_KEY = "child_run_id"
CANCELLED_MESSAGE = "子运行已取消"


def _inputs(ctx: NodeContext, config: SubflowConfig) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for name, value in config.inputs.items():
        resolved = ctx.resolve(value)
        if resolved is None and isinstance(value, Ref):
            continue
        values[name] = resolved
    return values


def child_failure(result: AgentCallResult) -> str:
    """子运行没成功时的说明：带上它的错误码和说明。"""
    if result.status == "cancelled":
        return CANCELLED_MESSAGE
    error = result.error
    if error is None:
        return "子运行失败"
    return f"子运行失败（{error.code.value}）：{error.message}"


class SubflowExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_config(node, SubflowConfig)
        ctx.check_cancelled()
        result = await ctx.call_agent(AgentCall(call_site=node.id, inputs=_inputs(ctx, config)))
        detail = {CHILD_RUN_KEY: result.run_id}
        try:
            ctx.charge_tokens(result.usage)
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message, detail=detail)
        if result.status != "succeeded":
            return failed(RunErrorCode.SUBFLOW_FAILED, child_failure(result), detail=detail)
        outputs = {
            item.name: result.outputs.get(item.name) for item in config.output_fields if item.name
        }
        return NodeOutcome(status="succeeded", outputs=outputs, detail=detail)
