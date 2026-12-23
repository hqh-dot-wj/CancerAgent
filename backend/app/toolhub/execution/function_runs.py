"""函数工具的一次执行（docs/design/executor-v1.md 10.3、10.5、10.6）：调用、试运行、analyze 共用。

后台接口（试运行、从代码生成、发布时核对签名）和调用（function_calls.py）都经 FunctionExecutor
连 executor。实现是 FunctionRunner，ToolhubServiceImpl 装配后挂在 app.state.toolhub_functions；
测试换成假的。

- run：kind 是 FUNCTION，入口固定是 main。超时由调用方算好：调用时取工具的 timeout_ms 和
  ctx.deadline 剩余时间中较小的那个，试运行取工具的 timeout_ms。返回前对输出（键和值）、错误信息、
  traceback、stdout、stderr 做第二道脱敏（第 7 节，executor/redact.py），名单是这次发出去的密钥值。
  有 output_schema 时按它校验输出：不合格的问题放进 output_issues，status 照样是 succeeded，
  由调用方决定怎么报（调用报 TOOL_FAILED，试运行照实显示）；
- analyze：kind 是 ANALYZE，断网，不带密钥和配置；成功时返回签名信息和按类型注解推出的 schema；
- 连不上 executor、executor 返回 5xx 或回复不合协议，都放进结果里（error_code 的映射同 run_code），
  不抛异常。取消照样抛出去。

实现上的约定（P3）：
- 请求：密钥的键用 function_rules.env_name 转成大写；arguments_json、config_json 总是对象（没有
  配置时是 {}），序列化时 ensure_ascii=False、allow_nan=False，转不成 JSON（NaN、孤立的代理字符、
  不是 JSON 的值）就不发，报 EXECUTOR_ERROR；超时不到 1 ms 不发，报 TIMEOUT；请求序列化后超过
  executor 的请求体上限 1 MiB 不发，报 RESOURCE_LIMIT。都同 run_code（17.3）；
- 输出：先脱敏再校验。output_schema 的问题里会带输出的键（如「不允许的字段 X」），先脱敏，密钥才不会
  经问题的路径和说明带出去；嵌套太深脱敏不了的整份丢掉，按 EXECUTOR_ERROR；
- 成功但输出不是对象时报 EXECUTOR_ERROR，stdout、stderr 照样给（已脱敏）；error_type 也过一遍脱敏；
- analyze：内存 256、arguments 是 {}、config 为空；default_json、schema_json 解不开的当作没有。
  成功却没带 analysis 的，按 EXECUTOR_ERROR。
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_ANALYZE,
    EXECUTION_KIND_FUNCTION,
    EXECUTION_STATUS_SUCCEEDED,
    ISOLATION_SANDBOX,
    Analysis,
    ExecuteRequest,
    ExecuteResponse,
    ExecutionLimits,
    Parameter,
    StreamPreview,
)
from app.toolhub.execution.code_calls import REQUEST_MAX_BYTES
from app.toolhub.execution.reading import ExecutionBase
from app.toolhub.execution.schemas import ISSUES_MAX, schema_issues
from app.toolhub.executor.client import ExecutorCaller, ExecutorReply
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure
from app.toolhub.executor.redact import Redactor
from app.toolhub.function_rules import env_name
from app.toolhub.function_tables import FUNCTION_MEMORY_DEFAULT_MB
from app.toolhub.service import StreamText

__all__ = [
    "ANALYZE_MEMORY_MB",
    "FUNCTION_ENTRY",
    "OUTPUT_ISSUES_MAX",
    "FunctionAnalysis",
    "FunctionAnalyzeResult",
    "FunctionCode",
    "FunctionExecutor",
    "FunctionInvocation",
    "FunctionParameter",
    "FunctionRunResult",
    "FunctionRunner",
    "OutputIssue",
    "encode_object",
]

FUNCTION_ENTRY = "main"
ANALYZE_MEMORY_MB = FUNCTION_MEMORY_DEFAULT_MB
OUTPUT_ISSUES_MAX = ISSUES_MAX
_MS_PER_SECOND = 1000
_EMPTY_OBJECT = b"{}"
_NO_OUTPUT = StreamText(text="", truncated=False, total_bytes=0)
_NO_TIME_LEFT = "剩余时间不够执行函数"
_TOO_LARGE = "代码、参数和配置合计超过 1 MiB"
_ARGUMENTS_NOT_JSON = "函数的参数转不成 JSON"
_CONFIG_NOT_JSON = "函数的配置转不成 JSON"
_BAD_OUTPUT = "工具执行服务返回的结果不是 JSON 对象"
_BAD_ANALYSIS = "工具执行服务返回的分析结果不合协议"

Status = Literal["succeeded", "failed", "timeout"]


@dataclass(frozen=True, slots=True)
class FunctionCode:
    """要跑的代码：版本或草稿里的几列。"""

    source: str
    memory_mb: int
    allowed_domains: tuple[str, ...] = ()  # 为空就完全断网
    output_schema: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class FunctionInvocation:
    """一次调用的参数、配置和密钥。"""

    arguments: Mapping[str, Any]
    timeout_ms: int
    request_id: str  # 幂等键：调用时取 ctx.idempotency_key，试运行时新生成；用户代码从 ctx 读
    config: Mapping[str, Any] = field(default_factory=dict)  # 非密钥配置，用户代码从 ctx.config 读
    # {配置项名: 值}；沙箱里的环境变量名是配置项名转大写（function_rules.env_name）
    secrets: Mapping[str, str] = field(default_factory=dict, repr=False)
    run_id: str = ""  # 只用于日志；试运行为空


@dataclass(frozen=True, slots=True)
class OutputIssue:
    """输出不合 output_schema 的一处。path 是相对输出的 JSON Pointer，根是空串。"""

    path: str
    message: str


@dataclass(frozen=True, slots=True)
class FunctionRunResult:
    status: Status
    output: Mapping[str, Any] | None  # 成功时是对象，已脱敏
    output_issues: tuple[OutputIssue, ...]  # 没有 output_schema 或校验通过时为空
    error_code: str | None  # executor 的错误码（5.7）；连不上时是 SANDBOX_ERROR
    error_type: str | None  # CODE_ERROR 时用户代码抛出的异常类名
    error_message: str | None
    traceback: str | None  # 只含用户代码的帧
    stdout: StreamText
    stderr: StreamText
    elapsed_ms: int


@dataclass(frozen=True, slots=True)
class FunctionParameter:
    """入口的一个参数（不含 ctx），对应 proto 的 Parameter。"""

    name: str
    keyword_only: bool
    has_default: bool
    default: Any = None  # 只有 default_known 时有意义
    default_known: bool = False  # 默认值能转成 JSON
    schema: Mapping[str, Any] | None = None  # 按类型注解推出来的，推不出来时为空
    description: str = ""  # docstring 里 Args 一段的说明


@dataclass(frozen=True, slots=True)
class FunctionAnalysis:
    """入口的签名（proto 的 Analysis）。发布时转成对象存进 tool_function_version.analysis。"""

    found: bool  # 入口存在且可以调用
    is_async: bool
    parameters: tuple[FunctionParameter, ...]
    takes_ctx: bool
    has_var_args: bool  # 有 *args 或 **kwargs
    has_positional_only: bool
    summary: str  # docstring 的第一段


@dataclass(frozen=True, slots=True)
class FunctionAnalyzeResult:
    status: Status
    analysis: FunctionAnalysis | None  # 成功时有
    error_code: str | None
    error_type: str | None
    error_message: str | None  # 导入模块时就抛了异常（语法错误等），这里是异常的说明
    traceback: str | None
    elapsed_ms: int


@runtime_checkable
class FunctionExecutor(Protocol):
    async def run(self, code: FunctionCode, invocation: FunctionInvocation) -> FunctionRunResult:
        """跑一次函数。失败放进结果里，不抛异常。"""
        ...

    async def analyze(
        self, source: str, *, request_id: str, timeout_ms: int
    ) -> FunctionAnalyzeResult:
        """读入口的签名。失败放进结果里，不抛异常。"""
        ...


# ---------------------------------------------------------------- JSON


def _reject_constant(name: str) -> Any:
    """NaN、Infinity 不是 JSON：入库、往下游传都会出错。"""
    raise ValueError(name)


def encode_object(value: Mapping[str, Any]) -> bytes | None:
    """参数、配置转成的 JSON 对象（UTF-8）；有 NaN、孤立的代理字符或不是 JSON 的值时为 None。"""
    try:
        return json.dumps(dict(value), ensure_ascii=False, allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError):
        return None


def _loaded(raw: bytes) -> tuple[bool, Any]:
    """(解得开, 值)：空字节、不是 JSON、有 NaN 的都解不开。"""
    if not raw:
        return False, None
    try:
        return True, json.loads(raw, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return False, None


# ---------------------------------------------------------------- 请求


def _run_request(
    code: FunctionCode, invocation: FunctionInvocation
) -> ExecuteRequest | ExecutorFailure:
    """FUNCTION 的请求；不用发就知道失败的，给出 ExecutorFailure。"""
    if invocation.timeout_ms < 1:
        return ExecutorFailure(ExecutorCode.TIMEOUT, _NO_TIME_LEFT)
    arguments = encode_object(invocation.arguments)
    if arguments is None:
        return ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, _ARGUMENTS_NOT_JSON)
    config = encode_object(invocation.config)
    if config is None:
        return ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, _CONFIG_NOT_JSON)
    return ExecuteRequest(
        request_id=invocation.request_id,
        run_id=invocation.run_id,
        kind=EXECUTION_KIND_FUNCTION,
        isolation=ISOLATION_SANDBOX,
        source=code.source,
        entry=FUNCTION_ENTRY,
        arguments_json=arguments,
        config_json=config,
        secrets={env_name(name): value for name, value in invocation.secrets.items()},
        allowed_domains=list(code.allowed_domains),
        limits=ExecutionLimits(timeout_ms=invocation.timeout_ms, memory_mb=code.memory_mb),
    )


def _analyze_request(source: str, request_id: str, timeout_ms: int) -> ExecuteRequest:
    """ANALYZE 的请求：断网，不带密钥和配置，arguments 是 {}。"""
    return ExecuteRequest(
        request_id=request_id,
        kind=EXECUTION_KIND_ANALYZE,
        isolation=ISOLATION_SANDBOX,
        source=source,
        entry=FUNCTION_ENTRY,
        arguments_json=_EMPTY_OBJECT,
        limits=ExecutionLimits(timeout_ms=timeout_ms, memory_mb=ANALYZE_MEMORY_MB),
    )


# ---------------------------------------------------------------- 响应：run


def _status_of(code: str) -> Status:
    return "timeout" if code == ExecutorCode.TIMEOUT else "failed"


def _redacted(text: str, redactor: Redactor) -> str | None:
    """executor 给的文本再脱敏一遍；空串当作没有。"""
    return redactor.text(text) if text else None


def _stream(preview: StreamPreview, redactor: Redactor) -> StreamText:
    """预览是 executor 截过的，这里只替换，不再截。"""
    return StreamText(
        text=redactor.text(preview.text),
        truncated=preview.truncated,
        total_bytes=preview.total_bytes,
    )


def _run_failed(
    code: str,
    message: str | None,
    elapsed_ms: int,
    streams: tuple[StreamText, StreamText] = (_NO_OUTPUT, _NO_OUTPUT),
) -> FunctionRunResult:
    """没拿到响应、没发出去，或者响应本身不对。"""
    return FunctionRunResult(
        status=_status_of(code),
        output=None,
        output_issues=(),
        error_code=code,
        error_type=None,
        error_message=message,
        traceback=None,
        stdout=streams[0],
        stderr=streams[1],
        elapsed_ms=elapsed_ms,
    )


def _output_of(raw: bytes, redactor: Redactor) -> dict[str, Any] | None:
    """成功时的输出，键和值都脱敏过；解不开、不是对象、嵌套太深脱敏不了时为 None。"""
    ok, value = _loaded(raw)
    if not ok or not isinstance(value, dict):
        return None
    try:
        redacted = redactor.value(value)
    except RecursionError:
        return None
    return redacted if isinstance(redacted, dict) else None


def _output_issues(
    schema: Mapping[str, Any] | None, output: Mapping[str, Any]
) -> tuple[OutputIssue, ...]:
    if schema is None:
        return ()
    issues = schema_issues(schema, output, limit=OUTPUT_ISSUES_MAX)
    return tuple(OutputIssue(path=issue.path, message=issue.message) for issue in issues)


def _run_result(
    reply: ExecuteResponse,
    measured_ms: int,
    output_schema: Mapping[str, Any] | None,
    redactor: Redactor,
) -> FunctionRunResult:
    elapsed_ms = reply.duration_ms or measured_ms
    streams = (_stream(reply.stdout, redactor), _stream(reply.stderr, redactor))
    if reply.status != EXECUTION_STATUS_SUCCEEDED:
        code = reply.error_code or ExecutorCode.RUNNER_ERROR.value
        failed = _run_failed(code, _redacted(reply.error_message, redactor), elapsed_ms, streams)
        return dataclasses.replace(
            failed,
            error_type=_redacted(reply.error_type, redactor),
            traceback=_redacted(reply.error_traceback, redactor),
        )
    output = _output_of(reply.output_json, redactor)
    if output is None:
        return _run_failed(ExecutorCode.EXECUTOR_ERROR.value, _BAD_OUTPUT, elapsed_ms, streams)
    return FunctionRunResult(
        status="succeeded",
        output=output,
        output_issues=_output_issues(output_schema, output),
        error_code=None,
        error_type=None,
        error_message=None,
        traceback=None,
        stdout=streams[0],
        stderr=streams[1],
        elapsed_ms=elapsed_ms,
    )


# ---------------------------------------------------------------- 响应：analyze


def _parameter(raw: Parameter) -> FunctionParameter:
    """default_json、schema_json 解不开的当作没有。"""
    known, default = _loaded(raw.default_json)
    parsed, schema = _loaded(raw.schema_json)
    return FunctionParameter(
        name=raw.name,
        keyword_only=raw.keyword_only,
        has_default=raw.has_default,
        default=default if known and raw.has_default else None,
        default_known=known and raw.has_default,
        schema=schema if parsed and isinstance(schema, dict) else None,
        description=raw.description,
    )


def _analysis(raw: Analysis) -> FunctionAnalysis:
    return FunctionAnalysis(
        found=raw.found,
        is_async=raw.is_async,
        parameters=tuple(_parameter(item) for item in raw.parameters),
        takes_ctx=raw.takes_ctx,
        has_var_args=raw.has_var_args,
        has_positional_only=raw.has_positional_only,
        summary=raw.summary,
    )


def _analyze_failed(code: str, message: str | None, elapsed_ms: int) -> FunctionAnalyzeResult:
    return FunctionAnalyzeResult(
        status=_status_of(code),
        analysis=None,
        error_code=code,
        error_type=None,
        error_message=message,
        traceback=None,
        elapsed_ms=elapsed_ms,
    )


def _analyze_result(reply: ExecuteResponse, measured_ms: int) -> FunctionAnalyzeResult:
    elapsed_ms = reply.duration_ms or measured_ms
    if reply.status != EXECUTION_STATUS_SUCCEEDED:
        # 导入模块时就抛了异常（语法错误等）：CODE_ERROR，带异常类型、说明和 traceback
        code = reply.error_code or ExecutorCode.RUNNER_ERROR.value
        failed = _analyze_failed(code, reply.error_message or None, elapsed_ms)
        return dataclasses.replace(
            failed,
            error_type=reply.error_type or None,
            traceback=reply.error_traceback or None,
        )
    if not reply.HasField("analysis"):
        return _analyze_failed(ExecutorCode.EXECUTOR_ERROR.value, _BAD_ANALYSIS, elapsed_ms)
    return FunctionAnalyzeResult(
        status="succeeded",
        analysis=_analysis(reply.analysis),
        error_code=None,
        error_type=None,
        error_message=None,
        traceback=None,
        elapsed_ms=elapsed_ms,
    )


# ---------------------------------------------------------------- 执行器


class FunctionRunner:
    """FunctionExecutor 的实现。client 和 run_code 共用，由 CodeRunner 关。"""

    def __init__(self, base: ExecutionBase, client: ExecutorCaller) -> None:
        self._base = base
        self._client = client

    async def _execute(self, request: ExecuteRequest) -> tuple[ExecutorReply, int]:
        """发一次，返回 (响应, 平台这边量的毫秒数)；超过 executor 请求体上限的不发。"""
        if request.ByteSize() > REQUEST_MAX_BYTES:
            return ExecutorFailure(ExecutorCode.RESOURCE_LIMIT, _TOO_LARGE), 0
        started = self._base.clock()
        reply = await self._client.execute(request)
        measured_ms = max(0, round((self._base.clock() - started) * _MS_PER_SECOND))
        return reply, measured_ms

    async def run(self, code: FunctionCode, invocation: FunctionInvocation) -> FunctionRunResult:
        request = _run_request(code, invocation)
        if isinstance(request, ExecutorFailure):
            return _run_failed(request.code.value, request.message, 0)
        reply, measured_ms = await self._execute(request)
        if isinstance(reply, ExecutorFailure):
            return _run_failed(reply.code.value, reply.message, measured_ms)
        # 第二道脱敏的名单：这次发出去的密钥值（第 7 节）
        redactor = Redactor(invocation.secrets.values())
        return _run_result(reply, measured_ms, code.output_schema, redactor)

    async def analyze(
        self, source: str, *, request_id: str, timeout_ms: int
    ) -> FunctionAnalyzeResult:
        if timeout_ms < 1:
            return _analyze_failed(ExecutorCode.TIMEOUT.value, _NO_TIME_LEFT, 0)
        reply, measured_ms = await self._execute(_analyze_request(source, request_id, timeout_ms))
        if isinstance(reply, ExecutorFailure):
            return _analyze_failed(reply.code.value, reply.message, measured_ms)
        return _analyze_result(reply, measured_ms)
