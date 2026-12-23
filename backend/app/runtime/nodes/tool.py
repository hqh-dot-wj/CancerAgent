"""工具节点的执行器（docs/design/agent-v1.md 第 3.3、7、26 节，toolhub-v1.md 8.4）。

- 操作：快照里没有、现在的描述里也没有时节点失败（TOOL_UNAVAILABLE），见 runtime/tool_calls.py。
- 参数：按配置逐个 ctx.resolve。引用取到 null（被跳过的节点）时不传这个参数，可选参数不传才合法；
  常量 null 照传。
- 调用：call_id 固定为 "node"。超时取配置的 timeout_ms 和操作声明的较小值，
  经 ToolCallContext.deadline 传给 toolhub。先发 tool.call；不需要确认的直接调用；需要确认的先按
  操作的输入结构校验参数，不合法的不请用户确认，节点失败 TOOL_ARGUMENTS_INVALID；合法的暂停，
  resume_data 是
  {"call": 调用（含给用户看的参数）, "item_id": 待处理项, "timeout_ms": 超时}。
  恢复后批准了才按这份参数调用；拒绝、确认超时都是没批准，节点失败 TOOL_REJECTED。
  调的时候 toolhub 才说要先确认的（取描述以后定义变了），重新取一次描述，同样暂停。
- 输出：text、json（结构化内容），加 output_fields 按 key 从结构化内容里取的字段，没有的为 null。
  失败时按 toolhub 的错误码失败，没给的按 TOOL_FAILED，超时是 TOOL_TIMEOUT。
- 详情：detail.tool_call，一项；等确认时 status 为 pending，处理后改成最终结果。
"""

from __future__ import annotations

from typing import Any

from app.agent.dsl import Ref, ToolConfig
from app.runtime.engine.context import (
    TOOL_NODE_CALL_ID,
    NodeContext,
    NodeError,
    NodeExecutionError,
    NodeOutcome,
    PlannedNode,
    ResumeInput,
    failed,
)
from app.runtime.enums import RunErrorCode
from app.runtime.harness.calls import node_config
from app.runtime.tool_calls import (
    CallOutcome,
    ConfirmationRequiredError,
    Invocation,
    ToolTarget,
    announce,
    argument_problem,
    find_target,
    invalid_arguments,
    invoke,
    is_approved,
    match_resolutions,
    pending_tool,
    record,
    reject,
    replan,
)
from app.toolhub.service import ToolCallResult

__all__ = ["ToolExecutor"]

_CALL = "call"
_ITEM = "item_id"
_TIMEOUT = "timeout_ms"
_NO_ERROR = NodeError(RunErrorCode.TOOL_FAILED, "工具调用失败")


def _arguments(ctx: NodeContext, config: ToolConfig) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for name, value in config.arguments.items():
        resolved = ctx.resolve(value)
        if resolved is None and isinstance(value, Ref):
            continue
        values[name] = resolved
    return values


def _timeout_ms(config: ToolConfig, target: ToolTarget) -> int:
    declared = target.descriptor.timeout_ms
    return declared if config.timeout_ms is None else min(config.timeout_ms, declared)


def _outputs(config: ToolConfig, result: ToolCallResult) -> dict[str, Any]:
    """text、json，加 output_fields；名字和 text、json 或前面的字段重了的不算（同节点规格）。"""
    data = dict(result.data) if result.data is not None else None
    outputs: dict[str, Any] = {"text": result.text, "json": data}
    for item in config.output_fields:
        if item.name and item.name not in outputs:
            outputs[item.name] = data.get(item.key) if data is not None else None
    return outputs


def _detail(item: dict[str, Any]) -> dict[str, Any]:
    return {"tool_call": item}


def _failed(call: Invocation, outcome: CallOutcome) -> NodeOutcome:
    error = outcome.error or _NO_ERROR
    return failed(error.code, error.message, detail=_detail(record(call, outcome)))


def _finished(node: PlannedNode, call: Invocation, outcome: CallOutcome) -> NodeOutcome:
    if outcome.status != "succeeded" or outcome.result is None:
        return _failed(call, outcome)
    outputs = _outputs(node_config(node, ToolConfig), outcome.result)
    return NodeOutcome(status="succeeded", outputs=outputs, detail=_detail(record(call, outcome)))


def _waiting(
    node: PlannedNode, ctx: NodeContext, call: Invocation, target: ToolTarget
) -> NodeOutcome:
    """暂停，等用户确认。"""
    item = ctx.pending_confirmation(pending_tool(target, call))
    timeout_ms = _timeout_ms(node_config(node, ToolConfig), target)
    return NodeOutcome(
        status="paused",
        pending=(item,),
        resume_data={_CALL: call.to_state(), _ITEM: item.item_id, _TIMEOUT: timeout_ms},
        detail=_detail(record(call)),
    )


async def _call(
    node: PlannedNode, ctx: NodeContext, call: Invocation, target: ToolTarget
) -> NodeOutcome:
    """不用确认的直接调；toolhub 说要先确认的，按现在的描述去请。"""
    timeout_ms = _timeout_ms(node_config(node, ToolConfig), target)
    try:
        outcome = await invoke(ctx, node.id, call, timeout_ms=timeout_ms)
    except ConfirmationRequiredError:
        finding = find_target(ctx, call.binding_id, call.operation)
        found = await replan(ctx, node.id, call, finding)
        if isinstance(found, ToolTarget):
            return _waiting(node, ctx, call, found)
        outcome = found
    return _finished(node, call, outcome)


class ToolExecutor:
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_config(node, ToolConfig)
        try:
            target = await find_target(ctx, config.binding_id, config.operation)
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message)
        call = Invocation(
            call_id=TOOL_NODE_CALL_ID,
            binding_id=config.binding_id,
            operation=config.operation,
            arguments=_arguments(ctx, config),
        )
        await announce(ctx, node.id, call)
        if not target.confirm:
            return await _call(node, ctx, call, target)
        problem = argument_problem(target, call)
        if problem is not None:
            return _failed(call, await invalid_arguments(ctx, node.id, call, message=problem))
        return _waiting(node, ctx, call, target)

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resumed: ResumeInput
    ) -> NodeOutcome:
        data = resumed.data
        call = Invocation.from_state(data[_CALL])
        (resolution,) = match_resolutions([str(data[_ITEM])], resumed.resolutions)
        if not is_approved(resolution):
            return _failed(call, await reject(ctx, node.id, call, resolution))
        timeout_ms = int(data[_TIMEOUT])
        outcome = await invoke(ctx, node.id, call, confirmed=True, timeout_ms=timeout_ms)
        return _finished(node, call, outcome)
