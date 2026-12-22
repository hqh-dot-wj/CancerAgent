"""工具调用的公共部分，工具节点和智能体节点共用（agent-v1.md 第 7、15.1、26 节，架构文档 9.4）。

- 找操作：函数名和确认策略取快照（RunMeta.bindings）里记的，定义取 describe_bindings 给的复核过的；
  快照里的 requires_confirmation 和现在的描述有一个为真就要确认。
- 调用：经 ctx.toolhub.call_operation；call_id 在节点里唯一（工具节点固定为 "node"），幂等键由
  ctx.tool_call 算。决定调用时发 tool.call，有结果时发 tool.result，两者按 call_id 配对。
- 结果：toolhub 的错误码映射成运行错误码（toolhub-v1.md 4.5），交回模型、写进预览的内容在这里拼。
  这些属于安全检查和上限，不跟运行框架的版本走（第 15.4 节），永远按当前代码执行。
- 步骤详情的一项：call_id、function_name（工具节点为 null）、binding_id、operation、arguments、
  status（pending、succeeded、failed、rejected、timeout）、elapsed_ms、result_preview、
  error（{code, message}，成功和等确认时为 null）；arguments、result_preview 按第 6.1 节截断。
  凭据由 toolhub 加在请求上、返回的文本已脱敏，这里不经手。
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Literal

from app.agent.dsl import SnapshotBindingOperation
from app.runtime.engine.context import NodeContext, NodeError, NodeExecutionError, Resolution
from app.runtime.engine.events import PendingTool, RunEventName, ToolCallData, ToolResultData
from app.runtime.engine.pool import encode_json
from app.runtime.engine.publisher import preview
from app.runtime.enums import RunErrorCode
from app.toolhub.service import OperationDescriptor, ToolCallResult, validate_arguments

__all__ = [
    "AGENT_FATAL_ERRORS",
    "RESULT_CONTENT_MAX_CHARS",
    "CallOutcome",
    "Invocation",
    "ToolTarget",
    "announce",
    "argument_problem",
    "find_target",
    "invalid_arguments",
    "invoke",
    "is_approved",
    "match_resolutions",
    "pending_tool",
    "record",
    "reject",
    "target_of",
]

CallStatus = Literal["succeeded", "failed", "rejected", "timeout"]

MS_PER_SECOND = 1000
# 交回模型的内容上限：同 toolhub 给 text 的上限（toolhub-v1.md 4.4）；没有文本、只有结构化内容时，
# 转成 JSON 文本后也按它截
RESULT_CONTENT_MAX_CHARS = 100_000
TRUNCATED_NOTE = "（结果超出长度上限，已截断）"
REJECTED_MESSAGE = "用户拒绝了这次调用，没有执行"
CONFIRMATION_TIMEOUT_MESSAGE = "等待确认超时，没有执行"
NOT_AN_OBJECT_MESSAGE = "参数不是 JSON 对象"

# toolhub 只给这几种错误码（toolhub-v1.md 4.5）；没给的、不认识的按 TOOL_FAILED
_TOOLHUB_ERRORS: Mapping[str, RunErrorCode] = MappingProxyType(
    {
        code.value: code
        for code in (
            RunErrorCode.TOOL_ARGUMENTS_INVALID,
            RunErrorCode.TOOL_FAILED,
            RunErrorCode.TOOL_TIMEOUT,
            RunErrorCode.TOOL_UNAVAILABLE,
            RunErrorCode.REPUBLISH_REQUIRED,
            RunErrorCode.HTTP_TARGET_NOT_ALLOWED,
        )
    }
)
_DEFAULT_MESSAGES: Mapping[RunErrorCode, str] = MappingProxyType(
    {
        RunErrorCode.TOOL_ARGUMENTS_INVALID: "参数不符合操作的输入结构",
        RunErrorCode.TOOL_TIMEOUT: "工具调用超时",
        RunErrorCode.TOOL_UNAVAILABLE: "工具现在不可用",
        RunErrorCode.REPUBLISH_REQUIRED: "工具已删除或被吊销，需要重新发布",
        RunErrorCode.HTTP_TARGET_NOT_ALLOWED: "工具的地址不在允许访问的范围内",
    }
)
_FAILED_MESSAGE = "工具返回了错误"
# 智能体节点里这几种让节点失败；其余失败、拒绝、确认超时都作为结果交回模型（第 15.1 节第 5 步）
AGENT_FATAL_ERRORS = frozenset(
    {
        RunErrorCode.TOOL_UNAVAILABLE,
        RunErrorCode.REPUBLISH_REQUIRED,
        RunErrorCode.HTTP_TARGET_NOT_ALLOWED,
    }
)


@dataclass(frozen=True, slots=True)
class ToolTarget:
    """一项可以调用的操作：快照里记的函数名，复核过的定义，以及要不要确认。"""

    descriptor: OperationDescriptor
    function_name: str
    confirm: bool

    @property
    def binding_id(self) -> str:
        return self.descriptor.binding_id

    @property
    def operation(self) -> str:
        return self.descriptor.operation


def target_of(recorded: SnapshotBindingOperation, descriptor: OperationDescriptor) -> ToolTarget:
    """快照和现在的描述有一个要确认就要确认（第 7 节：取更严的）。"""
    confirm = recorded.requires_confirmation or descriptor.requires_confirmation
    return ToolTarget(descriptor=descriptor, function_name=recorded.function_name, confirm=confirm)


def _unavailable(message: str) -> NodeExecutionError:
    return NodeExecutionError(RunErrorCode.TOOL_UNAVAILABLE, message)


async def find_target(ctx: NodeContext, binding_id: str, operation: str) -> ToolTarget:
    """工具节点要调的操作。快照里没有、现在的描述里也没有时节点失败：TOOL_UNAVAILABLE。"""
    binding = ctx.meta.bindings.get(binding_id)
    operations = binding.operations if binding is not None else []
    recorded = next((item for item in operations if item.operation == operation), None)
    if recorded is None:
        raise _unavailable(f"发布的版本里没有工具操作 {operation}")
    described = await ctx.toolhub.describe_bindings(ctx.meta.agent_id, [binding_id])
    current = described.get(binding_id, ())
    descriptor = next((item for item in current if item.operation == operation), None)
    if descriptor is None:
        raise _unavailable(f"工具操作 {operation} 现在不可调用")
    return target_of(recorded, descriptor)


@dataclass(frozen=True, slots=True)
class Invocation:
    """一次工具调用。call_id 在节点里唯一；function_name 工具节点为 None。

    raw_arguments 是模型给的、解析不成 JSON 对象的参数原文：这时 arguments 为空，调用不会发出去，
    原文只用于事件和详情里的预览。
    """

    call_id: str
    binding_id: str
    operation: str
    arguments: Mapping[str, Any]
    function_name: str | None = None
    raw_arguments: str | None = None

    @property
    def shown_arguments(self) -> Any:
        return self.raw_arguments if self.raw_arguments is not None else dict(self.arguments)

    def to_state(self) -> dict[str, Any]:
        """存进 resume_data：等确认的调用才存，它的参数一定是对象。"""
        return {
            "call_id": self.call_id,
            "binding_id": self.binding_id,
            "operation": self.operation,
            "arguments": dict(self.arguments),
            "function_name": self.function_name,
        }

    @classmethod
    def from_state(cls, raw: Mapping[str, Any]) -> Invocation:
        function_name = raw.get("function_name")
        return cls(
            call_id=str(raw["call_id"]),
            binding_id=str(raw["binding_id"]),
            operation=str(raw["operation"]),
            arguments=dict(raw["arguments"]),
            function_name=None if function_name is None else str(function_name),
        )


@dataclass(frozen=True, slots=True)
class CallOutcome:
    """一次调用的结果。content 是交回模型的内容（没加资料标记），预览也取它。"""

    status: CallStatus
    content: str
    elapsed_ms: int = 0
    error: NodeError | None = None
    result: ToolCallResult | None = None

    @property
    def fatal_for_agent(self) -> bool:
        return self.error is not None and self.error.code in AGENT_FATAL_ERRORS


def _clip(text: str, *, truncated: bool) -> str:
    if len(text) > RESULT_CONTENT_MAX_CHARS:
        text, truncated = text[:RESULT_CONTENT_MAX_CHARS], True
    return f"{text}\n{TRUNCATED_NOTE}" if truncated else text


def _success_content(result: ToolCallResult) -> str:
    """文本优先；没有文本只有结构化内容时给它的 JSON 文本。"""
    text = result.text
    if not text and result.data is not None:
        text = encode_json(dict(result.data))
    return _clip(text, truncated=result.truncated)


def _failure_content(error: NodeError, text: str = "") -> str:
    """失败也交回模型：带上错误码和说明；服务给的错误说明（isError 的文本）另起一行。"""
    head = f"调用失败（{error.code.value}）：{error.message}"
    detail = text if text and text != error.message else ""
    return _clip(f"{head}\n{detail}" if detail else head, truncated=False)


def _error_of(result: ToolCallResult) -> NodeError:
    """toolhub 的错误码 → 运行错误码：超时一律 TOOL_TIMEOUT，没给、不认识的按 TOOL_FAILED。"""
    if result.status == "timeout":
        code = RunErrorCode.TOOL_TIMEOUT
    else:
        code = _TOOLHUB_ERRORS.get(result.error_code or "", RunErrorCode.TOOL_FAILED)
    message = result.error_message or result.text or _DEFAULT_MESSAGES.get(code, _FAILED_MESSAGE)
    return NodeError(code, message)


def _outcome_of(result: ToolCallResult) -> CallOutcome:
    if result.status == "succeeded":
        content = _success_content(result)
        return CallOutcome("succeeded", content, result.elapsed_ms, result=result)
    error = _error_of(result)
    content = _failure_content(error, result.text)
    return CallOutcome(result.status, content, result.elapsed_ms, error, result)


def _result_preview(outcome: CallOutcome) -> Any:
    return preview(outcome.content) if outcome.content else None


async def announce(ctx: NodeContext, node_id: str, call: Invocation) -> None:
    """决定调用时发 tool.call；要确认的在暂停之前发。"""
    data = ToolCallData(
        node_id=node_id,
        call_id=call.call_id,
        binding_id=call.binding_id,
        operation=call.operation,
        arguments_preview=preview(call.shown_arguments),
    )
    await ctx.emit(RunEventName.TOOL_CALL, data)


async def _report(ctx: NodeContext, node_id: str, call: Invocation, outcome: CallOutcome) -> None:
    data = ToolResultData(
        node_id=node_id,
        call_id=call.call_id,
        status=outcome.status,
        elapsed_ms=outcome.elapsed_ms,
        result_preview=_result_preview(outcome),
    )
    await ctx.emit(RunEventName.TOOL_RESULT, data)


async def invoke(
    ctx: NodeContext, node_id: str, call: Invocation, *, timeout_ms: int | None = None
) -> CallOutcome:
    """调一次操作并发 tool.result。timeout_ms 给了就和整次运行的截止时刻取早的（工具节点用）。

    toolhub 不抛业务异常；抛出来的是程序错误，原样往上抛，由引擎记成 INTERNAL_ERROR。
    """
    ctx.check_cancelled()
    call_ctx = ctx.tool_call(call.call_id)
    if timeout_ms is not None:
        deadline = min(call_ctx.deadline, time.monotonic() + timeout_ms / MS_PER_SECOND)
        call_ctx = replace(call_ctx, deadline=deadline)
    result = await ctx.toolhub.call_operation(
        call.binding_id, call.operation, call.arguments, call_ctx
    )
    outcome = _outcome_of(result)
    await _report(ctx, node_id, call, outcome)
    return outcome


async def reject(
    ctx: NodeContext, node_id: str, call: Invocation, resolution: Resolution
) -> CallOutcome:
    """没批准：拒绝和确认超时都按拒绝处理（第 5.1 节），发 tool.result（rejected）。"""
    message = CONFIRMATION_TIMEOUT_MESSAGE if resolution.timed_out else REJECTED_MESSAGE
    error = NodeError(RunErrorCode.TOOL_REJECTED, message)
    outcome = CallOutcome("rejected", message, error=error)
    await _report(ctx, node_id, call, outcome)
    return outcome


def argument_problem(target: ToolTarget, call: Invocation) -> str | None:
    """发出调用之前就能看出的参数问题，没有时为 None。

    解析不成 JSON 对象的都算；要确认的再按复核过的输入结构校验（架构文档 9.4：先校验参数、再确认），
    不合法的不请用户确认。不用确认的交给 call_operation 校验，那里用的是同一个函数。
    """
    if call.raw_arguments is not None:
        return NOT_AN_OBJECT_MESSAGE
    if not target.confirm:
        return None
    return validate_arguments(target.descriptor.input_schema, call.arguments)


async def invalid_arguments(
    ctx: NodeContext, node_id: str, call: Invocation, *, message: str = NOT_AN_OBJECT_MESSAGE
) -> CallOutcome:
    """参数不合法（说明来自 argument_problem）：不发出调用，按 TOOL_ARGUMENTS_INVALID 交回。"""
    error = NodeError(RunErrorCode.TOOL_ARGUMENTS_INVALID, message)
    outcome = CallOutcome("failed", _failure_content(error), error=error)
    await _report(ctx, node_id, call, outcome)
    return outcome


def record(call: Invocation, outcome: CallOutcome | None = None) -> dict[str, Any]:
    """步骤详情里的一项；outcome 为 None 表示还在等确认（status 为 pending）。"""
    item: dict[str, Any] = {
        "call_id": call.call_id,
        "function_name": call.function_name,
        "binding_id": call.binding_id,
        "operation": call.operation,
        "arguments": preview(call.shown_arguments),
        "status": "pending",
        "elapsed_ms": 0,
        "result_preview": None,
        "error": None,
    }
    if outcome is not None:
        error = outcome.error
        item.update(
            status=outcome.status,
            elapsed_ms=outcome.elapsed_ms,
            result_preview=_result_preview(outcome),
            error=None if error is None else {"code": error.code.value, "message": error.message},
        )
    return item


def pending_tool(target: ToolTarget, call: Invocation) -> PendingTool:
    """确认卡片上的内容：参数原样显示，不截断（第 5.3 节）。"""
    descriptor = target.descriptor
    return PendingTool(
        binding_id=call.binding_id,
        operation=call.operation,
        title=descriptor.title,
        tool_name=descriptor.tool_name,
        arguments=dict(call.arguments),
        side_effect=descriptor.side_effect,
    )


def is_approved(resolution: Resolution) -> bool:
    """批准了而且没超时才算；approved 为假、为 None，或者 timed_out 为真，都是没批准。"""
    return resolution.approved is True and not resolution.timed_out


def match_resolutions(
    item_ids: Sequence[str], resolutions: Sequence[Resolution]
) -> tuple[Resolution, ...]:
    """按暂停时 pending 的顺序对上处理结果；个数或 item_id 对不上是引擎的错。"""
    if len(item_ids) != len(resolutions):
        raise RuntimeError("恢复时的处理结果和暂停时的待处理项个数不一样")
    pairs = zip(item_ids, resolutions, strict=True)
    if any(item_id != resolution.item_id for item_id, resolution in pairs):
        raise RuntimeError("恢复时的处理结果和暂停时的待处理项对不上")
    return tuple(resolutions)
