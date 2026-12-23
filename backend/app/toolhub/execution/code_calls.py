"""代码节点的 run_code（docs/design/executor-v1.md 8.3），归 P1。

一次执行的顺序：
1. 超时取节点配置和 ctx.deadline 剩余时间中较小的那个；剩余时间已经用完就不发，直接按超时返回；
2. 组 ExecuteRequest：request_id 是 ctx.idempotency_key（executor 按它记日志），kind 是 CODE，
   isolation 是 SANDBOX，入口固定是 main；没有密钥、配置和域名。输入转不成 JSON，或者序列化后
   超过 executor 的请求体上限 1 MiB，也不发；
3. 经 ExecutorCaller 发送（executor/client.py）。被取消时 CancelledError 照样抛出，连接随之关掉；
4. 映射成 CodeCallResult：成功时 output 是 main 返回的对象；executor 判定的失败照搬错误码、说明和
   traceback；没拿到响应的按 executor/errors.py 的映射。

不抛业务异常，不自动重试。stdout、stderr 是 executor 给的预览（已脱敏、各 64 KiB），这里不再截；
detail 里只存前 8 KiB 由 runtime 截（runtime/nodes/code.py）。代码节点没有密钥，不用再脱敏一遍。
elapsed_ms 优先用 executor 量的耗时，没拿到响应时用平台这边从发出到返回的时间。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Literal

from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_CODE,
    EXECUTION_STATUS_SUCCEEDED,
    ISOLATION_SANDBOX,
    ExecuteRequest,
    ExecuteResponse,
    ExecutionLimits,
    StreamPreview,
)
from app.toolhub.execution.reading import ExecutionBase
from app.toolhub.executor.client import ExecutorCaller
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure
from app.toolhub.service import CodeCall, CodeCallResult, StreamText, ToolCallContext

__all__ = ["ENTRY", "REQUEST_MAX_BYTES", "CodeRunner"]

ENTRY = "main"
# executor 的请求体上限（executor-v1.md 4.2）
REQUEST_MAX_BYTES = 1024 * 1024
_MS_PER_SECOND = 1000
_NO_OUTPUT = StreamText(text="", truncated=False, total_bytes=0)
_NO_TIME_LEFT = "运行的剩余时间不够执行代码"
_TOO_LARGE = "代码和输入合计超过 1 MiB"
_NOT_JSON = "代码节点的输入转不成 JSON"
_BAD_OUTPUT = "工具执行服务返回的结果不是 JSON 对象"

type Status = Literal["succeeded", "failed", "timeout"]


def _reject_constant(name: str) -> Any:
    """NaN、Infinity 不是 JSON：入库、往下游传都会出错。"""
    raise ValueError(name)


def _arguments_json(arguments: Mapping[str, Any]) -> bytes | None:
    """按 main 的参数传的对象；转不成 JSON 时为 None。"""
    try:
        text = json.dumps(dict(arguments), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return None
    return text.encode()


def _output_of(raw: bytes) -> dict[str, Any] | None:
    """成功时的结果：解不开或者不是对象时为 None。"""
    try:
        value = json.loads(raw, parse_constant=_reject_constant)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _stream(preview: StreamPreview) -> StreamText:
    return StreamText(
        text=preview.text, truncated=preview.truncated, total_bytes=preview.total_bytes
    )


def _status_of(code: str) -> Status:
    return "timeout" if code == ExecutorCode.TIMEOUT else "failed"


def _failed(code: ExecutorCode, message: str, elapsed_ms: int) -> CodeCallResult:
    """没跑起来或者没拿到响应：没有 stdout、stderr 和 traceback。"""
    return CodeCallResult(
        status=_status_of(code),
        output=None,
        error_code=code.value,
        error_message=message,
        traceback=None,
        stdout=_NO_OUTPUT,
        stderr=_NO_OUTPUT,
        elapsed_ms=elapsed_ms,
    )


def _from_reply(reply: ExecuteResponse, measured_ms: int) -> CodeCallResult:
    elapsed_ms = reply.duration_ms or measured_ms
    stdout, stderr = _stream(reply.stdout), _stream(reply.stderr)
    if reply.status == EXECUTION_STATUS_SUCCEEDED:
        output = _output_of(reply.output_json)
        if output is None:
            return _failed(ExecutorCode.EXECUTOR_ERROR, _BAD_OUTPUT, elapsed_ms)
        return CodeCallResult(
            status="succeeded",
            output=output,
            error_code=None,
            error_message=None,
            traceback=None,
            stdout=stdout,
            stderr=stderr,
            elapsed_ms=elapsed_ms,
        )
    code = reply.error_code or ExecutorCode.RUNNER_ERROR.value
    return CodeCallResult(
        status=_status_of(code),
        output=None,
        error_code=code,
        error_message=reply.error_message or None,
        traceback=reply.error_traceback or None,
        stdout=stdout,
        stderr=stderr,
        elapsed_ms=elapsed_ms,
    )


class CodeRunner:
    """ToolhubServiceImpl.run_code 的实现；client 归它关。"""

    def __init__(self, base: ExecutionBase, client: ExecutorCaller) -> None:
        self._base = base
        self._client = client

    async def aclose(self) -> None:
        await self._client.aclose()

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self._base.clock() - started) * _MS_PER_SECOND))

    async def run(self, call: CodeCall, ctx: ToolCallContext) -> CodeCallResult:
        started = self._base.clock()
        left_ms = int((ctx.deadline - started) * _MS_PER_SECOND)
        timeout_ms = min(call.timeout_ms, left_ms)
        if timeout_ms < 1:
            return _failed(ExecutorCode.TIMEOUT, _NO_TIME_LEFT, 0)
        arguments = _arguments_json(call.arguments)
        if arguments is None:
            return _failed(ExecutorCode.EXECUTOR_ERROR, _NOT_JSON, 0)
        request = ExecuteRequest(
            request_id=ctx.idempotency_key,
            run_id=ctx.run_id,
            kind=EXECUTION_KIND_CODE,
            isolation=ISOLATION_SANDBOX,
            source=call.source,
            entry=ENTRY,
            arguments_json=arguments,
            limits=ExecutionLimits(timeout_ms=timeout_ms, memory_mb=call.memory_mb),
        )
        if request.ByteSize() > REQUEST_MAX_BYTES:
            return _failed(ExecutorCode.RESOURCE_LIMIT, _TOO_LARGE, 0)
        reply = await self._client.execute(request)
        measured_ms = self._elapsed_ms(started)
        if isinstance(reply, ExecutorFailure):
            return _failed(reply.code, reply.message, measured_ms)
        return _from_reply(reply, measured_ms)
