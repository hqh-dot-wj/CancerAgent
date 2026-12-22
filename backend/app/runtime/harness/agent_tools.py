"""智能体工具（docs/design/agent-v1.md 第 28.1、28.5 节）：把已发布的智能体当作一个函数交给模型。

- 函数：config.agent_tools 每项一个，名字是 name；说明为空时用目标的说明，再空用目标的名称。
  参数按目标的输入生成 JSON Schema：任务型按开始节点的 inputs（必填、又没有默认值的列进
  required），对话型是必填的 query（string）。目标取 RunMeta.targets（准备时按快照的 subflows
  一次取好），调用点是「节点 id/目标智能体 id」；快照里没有这个调用点、或者目标已经不在了，
  节点失败（SUBFLOW_FAILED），同配置里的工具绑定快照里没有时一样。
- 调用：值为 null 的参数当作没给；解析不成 JSON 对象、不合生成的 JSON Schema 的作为
  TOOL_ARGUMENTS_INVALID 交回，不建子运行。合法的经 ctx.call_agent 跑一个子运行，不请用户确认；
  还没建子运行就失败的（调用链太深、输入不合目标的声明）同样作为结果交回。
- 结果交回模型：任务型是输出的 JSON，对话型是回答的文本，按工具结果的上限截断；失败时是
  「调用失败（错误码）：说明」，错误码和说明是子运行的，子运行被取消按 SUBFLOW_FAILED。
- 事件和详情：tool.call、tool.result 和 detail.tool_calls 的每一项 binding_id、operation 为 null，
  带 agent_id；结果带 child_run_id，还没建子运行的为 null。
- 用量：子运行的用量由 ToolTurn 计入这个步骤和整次运行，超了整次运行的 token 上限按
  TOKEN_LIMIT_EXCEEDED 让节点失败；这次调用照样先记进详情。
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

from app.agent.dsl import (
    SUBFLOW_QUERY_INPUT,
    SUBFLOW_TEXT_OUTPUT,
    AgentTool,
    FieldDecl,
    VarType,
)
from app.agent.enums import AgentKind
from app.agent.service import AgentIo
from app.model_hub.domain import ToolSpec
from app.runtime.engine.context import (
    AgentCall,
    AgentCallResult,
    NodeContext,
    NodeError,
    NodeExecutionError,
    RunMeta,
    StepUsage,
)
from app.runtime.engine.events import RunEventName, ToolCallData, ToolResultData
from app.runtime.engine.pool import encode_json
from app.runtime.engine.publisher import preview
from app.runtime.enums import RunErrorCode
from app.runtime.tool_calls import (
    NOT_AN_OBJECT_MESSAGE,
    RESULT_CONTENT_MAX_CHARS,
    TRUNCATED_NOTE,
)
from app.toolhub.service import validate_arguments

__all__ = [
    "AgentFunction",
    "AgentToolCall",
    "AgentToolOutcome",
    "agent_functions",
    "call_agent_tool",
    "parameters_schema",
]

MS_PER_SECOND = 1000
# 调用点：「节点 id/目标智能体 id」（第 28.4 节）
CALL_SITE_SEPARATOR = "/"
CANCELLED_MESSAGE = "子运行已取消"
FAILED_MESSAGE = "子运行失败"

_PARAMETER_TYPES: Mapping[VarType, Mapping[str, Any]] = MappingProxyType(
    {
        VarType.STRING: {"type": "string"},
        VarType.NUMBER: {"type": "number"},
        VarType.BOOLEAN: {"type": "boolean"},
        VarType.ARRAY_STRING: {"type": "array", "items": {"type": "string"}},
    }
)
# 对话型目标的参数（第 28.1 节）：一个必填的 query
_CHAT_INPUTS = (FieldDecl(name=SUBFLOW_QUERY_INPUT, type=VarType.STRING, required=True),)

ResultStatus = Literal["succeeded", "failed"]


# ---------------------------------------------------------------- 函数


@dataclass(frozen=True, slots=True)
class AgentFunction:
    """给模型的一个智能体工具。"""

    name: str
    description: str
    parameters: Mapping[str, Any]
    call_site: str
    agent_id: str
    kind: AgentKind

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.name, description=self.description, input_schema=dict(self.parameters)
        )


def _string_rules(decl: FieldDecl) -> dict[str, Any]:
    rules: dict[str, Any] = {}
    if decl.options:
        rules["enum"] = list(decl.options)
    if decl.max_length is not None:
        rules["maxLength"] = decl.max_length
    return rules


def _parameter(decl: FieldDecl) -> dict[str, Any]:
    schema = dict(_PARAMETER_TYPES.get(decl.type, {}))
    description = decl.description or decl.label
    if description:
        schema["description"] = description
    if decl.type == VarType.STRING:
        schema.update(_string_rules(decl))
    return schema


def parameters_schema(target: AgentIo) -> dict[str, Any]:
    """函数的参数：任务型按开始节点的 inputs，对话型是必填的 query；有默认值的可以不给。"""
    decls: tuple[FieldDecl, ...] = _CHAT_INPUTS
    if target.kind != AgentKind.CHAT:
        decls = tuple(decl for decl in target.inputs if decl.name)
    return {
        "type": "object",
        "properties": {decl.name: _parameter(decl) for decl in decls},
        "required": [decl.name for decl in decls if decl.required and decl.default is None],
        "additionalProperties": False,
    }


def _function(meta: RunMeta, node_id: str, tool: AgentTool) -> AgentFunction:
    call_site = f"{node_id}{CALL_SITE_SEPARATOR}{tool.agent_id}"
    version_id = meta.subflows.get(call_site)
    target = None if version_id is None else meta.targets.get(version_id)
    if target is None:
        message = f"发布的版本里没有智能体工具 {tool.name} 的目标，或者目标已经不存在"
        raise NodeExecutionError(RunErrorCode.SUBFLOW_FAILED, message)
    return AgentFunction(
        name=tool.name,
        description=tool.description or target.description or target.name or tool.name,
        parameters=parameters_schema(target),
        call_site=call_site,
        agent_id=target.agent_id,
        kind=target.kind,
    )


def agent_functions(
    meta: RunMeta, node_id: str, tools: Sequence[AgentTool]
) -> dict[str, AgentFunction]:
    """配置里的智能体工具，按配置的顺序；名字为空的不算，重了的只留第一个（校验会拦住）。"""
    functions: dict[str, AgentFunction] = {}
    for tool in tools:
        if tool.name and tool.name not in functions:
            functions[tool.name] = _function(meta, node_id, tool)
    return functions


# ---------------------------------------------------------------- 调用


@dataclass(frozen=True, slots=True)
class AgentToolCall:
    """模型的一次调用。call_id 是节点里唯一的那个；arguments 解析不成 JSON 对象时为 None，
    raw_arguments 是模型给的原文。"""

    node_id: str
    call_id: str
    function: AgentFunction
    arguments: Mapping[str, Any] | None
    raw_arguments: str

    @property
    def shown_arguments(self) -> Any:
        return self.raw_arguments if self.arguments is None else dict(self.arguments)


@dataclass(frozen=True, slots=True)
class AgentToolOutcome:
    """一次调用的结果：record 进 detail.tool_calls，content 交回模型，usage 是子运行的。"""

    record: dict[str, Any]
    content: str
    failed: bool
    usage: StepUsage = field(default_factory=StepUsage)


@dataclass(frozen=True, slots=True)
class _Settled:
    status: ResultStatus
    content: str
    error: NodeError | None = None
    child_run_id: str | None = None
    usage: StepUsage = field(default_factory=StepUsage)


def _clip(text: str) -> str:
    if len(text) <= RESULT_CONTENT_MAX_CHARS:
        return text
    return f"{text[:RESULT_CONTENT_MAX_CHARS]}\n{TRUNCATED_NOTE}"


def _failure(error: NodeError, *, child: AgentCallResult | None = None) -> _Settled:
    content = _clip(f"调用失败（{error.code.value}）：{error.message}")
    if child is None:
        return _Settled("failed", content, error)
    return _Settled("failed", content, error, child.run_id, child.usage)


def _settled(function: AgentFunction, result: AgentCallResult) -> _Settled:
    if result.status == "succeeded":
        if function.kind == AgentKind.CHAT:
            content = str(result.outputs.get(SUBFLOW_TEXT_OUTPUT) or "")
        else:
            content = encode_json(dict(result.outputs))
        return _Settled("succeeded", _clip(content), None, result.run_id, result.usage)
    if result.status == "cancelled":
        return _failure(NodeError(RunErrorCode.SUBFLOW_FAILED, CANCELLED_MESSAGE), child=result)
    error = result.error or NodeError(RunErrorCode.SUBFLOW_FAILED, FAILED_MESSAGE)
    return _failure(error, child=result)


def _given(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """值为 null 的参数当作没给：可选的输入不给就按默认值。"""
    return {name: value for name, value in arguments.items() if value is not None}


async def _invoke(ctx: NodeContext, call: AgentToolCall) -> _Settled:
    if call.arguments is None:
        return _failure(NodeError(RunErrorCode.TOOL_ARGUMENTS_INVALID, NOT_AN_OBJECT_MESSAGE))
    inputs = _given(call.arguments)
    problem = validate_arguments(call.function.parameters, inputs)
    if problem is not None:
        return _failure(NodeError(RunErrorCode.TOOL_ARGUMENTS_INVALID, problem))
    ctx.check_cancelled()
    try:
        result = await ctx.call_agent(AgentCall(call_site=call.function.call_site, inputs=inputs))
    except NodeExecutionError as exc:
        return _failure(NodeError(exc.code, exc.message))
    return _settled(call.function, result)


def _record(call: AgentToolCall, settled: _Settled, elapsed_ms: int) -> dict[str, Any]:
    """detail.tool_calls 的一项：同工具调用的各项，binding_id、operation 为 null，另带两项。"""
    error = settled.error
    return {
        "call_id": call.call_id,
        "function_name": call.function.name,
        "binding_id": None,
        "operation": None,
        "agent_id": call.function.agent_id,
        "arguments": preview(call.shown_arguments),
        "status": settled.status,
        "elapsed_ms": elapsed_ms,
        "result_preview": preview(settled.content) if settled.content else None,
        "error": None if error is None else {"code": error.code.value, "message": error.message},
        "child_run_id": settled.child_run_id,
    }


async def call_agent_tool(ctx: NodeContext, call: AgentToolCall) -> AgentToolOutcome:
    """发 tool.call，跑子运行，发 tool.result；记账交给调用方（ToolTurn）。"""
    function = call.function
    announced = ToolCallData(
        node_id=call.node_id,
        call_id=call.call_id,
        agent_id=function.agent_id,
        arguments_preview=preview(call.shown_arguments),
    )
    await ctx.emit(RunEventName.TOOL_CALL, announced)
    started = time.monotonic()
    settled = await _invoke(ctx, call)
    elapsed_ms = int((time.monotonic() - started) * MS_PER_SECOND)
    reported = ToolResultData(
        node_id=call.node_id,
        call_id=call.call_id,
        status=settled.status,
        elapsed_ms=elapsed_ms,
        result_preview=preview(settled.content) if settled.content else None,
        child_run_id=settled.child_run_id,
    )
    await ctx.emit(RunEventName.TOOL_RESULT, reported)
    return AgentToolOutcome(
        record=_record(call, settled, elapsed_ms),
        content=settled.content,
        failed=settled.status != "succeeded",
        usage=settled.usage,
    )
