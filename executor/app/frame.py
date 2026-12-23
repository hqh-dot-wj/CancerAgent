"""结果帧（5.4）：只当数据看，校验形状后映射成 ExecuteResponse。

运行器在 stdout 上写一个 JSON 对象后退出。executor 不信它：
- 帧缺失、读不全、不是合法 JSON、形状不对，都算 RUNNER_ERROR（判定在 execution.py）；
- 返回值再查一遍（根是对象、数有限、整数不越界、没有 \\u0000、嵌套不超过 32 层、不超过 1 MiB）；
- 错误信息、traceback、流预览按协议的上限再截一次；
- 返回前对整个响应再脱敏一遍（第 7 节）：返回值按 JSON 解析后每个字符串（含键）都过一遍再序列化，
  错误的类名、消息、traceback 和 stdout、stderr 的预览先脱敏后截断，分析结果里的文本也过一遍。
error_type 只在 CODE_ERROR 时填，是用户代码抛出的异常类名。
脚本的结果帧多几个字段，后面还能跟一块工作区快照，见 script_frame.py。
"""

from __future__ import annotations

from typing import TypeGuard, cast

from app.generated.executor.v1 import executor_pb2
from app.jsonsafe import dumps_compact, loads_strict, output_scalar, utf8_text, walk_problem
from app.redact import NO_REDACTION, Redactor
from runner.protocol import (
    BUNDLE_ERROR_CODES,
    CODE_ERROR,
    ERROR_MESSAGE_MAX_CHARS,
    ERROR_TYPE_MAX_CHARS,
    ISOLATION_UNAVAILABLE,
    KIND_ANALYZE,
    MEMORY_LIMIT,
    OUTPUT_MAX_BYTES,
    OUTPUT_MAX_DEPTH,
    PACKAGE_INVALID,
    PROTOCOL_VERSION,
    RUNNER_ERROR,
    RUNNER_ERROR_CODES,
    RUNTIME_UNAVAILABLE,
    SANDBOX_BUSY,
    SANDBOX_ERROR,
    STREAM_PREVIEW_BYTES,
    TIMEOUT,
    TRACEBACK_MAX_BYTES,
    AnalysisInfo,
    ParameterInfo,
    RunnerFailure,
    RunnerKind,
    RunnerResult,
    StreamCapture,
)

# 读结果帧的上限。按 JSON 转义的最坏情况算：返回值按 UTF-8 计不超过 1 MiB，转成 \uXXXX 最多 3 倍；
# 流预览和 traceback 每个字节最多转成 6 个字节；错误信息每个字符最多 12 个字节（代理对）；再留余量。
UTF8_ESCAPE_WORST = 3
BYTE_ESCAPE_WORST = 6
CHAR_ESCAPE_WORST = 12
FRAME_SLACK_BYTES = 64 * 1024
FRAME_MAX_BYTES = (
    OUTPUT_MAX_BYTES * UTF8_ESCAPE_WORST
    + (2 * STREAM_PREVIEW_BYTES + TRACEBACK_MAX_BYTES) * BYTE_ESCAPE_WORST
    + ERROR_MESSAGE_MAX_CHARS * CHAR_ESCAPE_WORST
    + FRAME_SLACK_BYTES
)

STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
FRAME_KEYS = frozenset({"v", "status", "output", "error", "stdout", "stderr", "analysis"})
# 带包的执行还会报包、工作区不合规；没带包的结果帧里出现这两个错误码，算坏帧
PACKAGED_ERROR_CODES = RUNNER_ERROR_CODES | BUNDLE_ERROR_CODES
ANALYSIS_FLAGS = ("found", "is_async", "takes_ctx", "has_var_args", "has_positional_only")

# executor 自己判定的错误码的说明（运行器判定的用运行器给的消息）
MESSAGES = {
    SANDBOX_BUSY: "执行排队超时，可以稍后重试",
    SANDBOX_ERROR: "沙箱没有起来，用户代码没有运行",
    RUNNER_ERROR: "运行器没有返回有效的结果",
    TIMEOUT: "执行超时，已强制结束",
    MEMORY_LIMIT: "内存超出上限，进程被系统终止",
    ISOLATION_UNAVAILABLE: "要求的隔离级别现在不可用",
    RUNTIME_UNAVAILABLE: "没有这个运行环境",
    PACKAGE_INVALID: "包的内容和摘要对不上",
}


def is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _stream_ok(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != {"text", "truncated", "total_bytes"}:
        return False
    total = value["total_bytes"]
    return (
        isinstance(value["text"], str)
        and isinstance(value["truncated"], bool)
        and is_int(total)
        and total >= 0
    )


def _failure_ok(value: object, codes: frozenset[str]) -> bool:
    if not isinstance(value, dict) or set(value) != {"code", "type", "message", "traceback"}:
        return False
    texts = (value["code"], value["type"], value["message"], value["traceback"])
    return all(isinstance(text, str) for text in texts) and value["code"] in codes


def _json_ok(value: object) -> bool:
    return walk_problem(value, max_depth=OUTPUT_MAX_DEPTH, scalar=output_scalar) is None


def _parameter_ok(value: object) -> bool:
    if not isinstance(value, dict) or not {"name", "keyword_only", "has_default"} <= set(value):
        return False
    flags_ok = isinstance(value["keyword_only"], bool) and isinstance(value["has_default"], bool)
    schema = value.get("schema", {})
    return (
        isinstance(value["name"], str)
        and flags_ok
        and isinstance(value.get("description", ""), str)
        and isinstance(schema, dict)
        and _json_ok(schema)
        and _json_ok(value.get("default"))
    )


def _analysis_ok(value: object) -> bool:
    if not isinstance(value, dict) or not isinstance(value.get("summary"), str):
        return False
    if not all(isinstance(value.get(flag), bool) for flag in ANALYSIS_FLAGS):
        return False
    parameters = value.get("parameters")
    return isinstance(parameters, list) and all(_parameter_ok(item) for item in parameters)


def _output_ok(value: object) -> bool:
    if not isinstance(value, dict) or not _json_ok(value):
        return False
    return len(dumps_compact(value)) <= OUTPUT_MAX_BYTES


def _outcome_ok(frame: dict[str, object], codes: frozenset[str]) -> bool:
    """失败时只有 error，成功时没有 error。"""
    if frame["status"] == STATUS_FAILED:
        nothing = frame["output"] is None and frame["analysis"] is None
        return nothing and _failure_ok(frame["error"], codes)
    return frame["status"] == STATUS_SUCCEEDED and frame["error"] is None


def load_frame(
    raw: bytes, *, keys: frozenset[str], codes: frozenset[str]
) -> dict[str, object] | None:
    """各种结果帧都要过的检查：字段正好是 keys，协议版本、两路输出和 error 的形状都对。"""
    try:
        value = loads_strict(raw)
    except ValueError:
        return None
    if not isinstance(value, dict) or set(value) != keys:
        return None
    if value["v"] != PROTOCOL_VERSION or not is_int(value["v"]):
        return None
    if not (_stream_ok(value["stdout"]) and _stream_ok(value["stderr"])):
        return None
    return value if _outcome_ok(value, codes) else None


def _result_ok(frame: dict[str, object], kind: RunnerKind) -> bool:
    """成功时：analyze 只有 analysis，别的只有 output。"""
    if kind == KIND_ANALYZE:
        return frame["output"] is None and _analysis_ok(frame["analysis"])
    return frame["analysis"] is None and _output_ok(frame["output"])


def parse_frame(raw: bytes, kind: RunnerKind, *, packaged: bool = False) -> RunnerResult | None:
    """把 stdout 上读到的字节解析成结果帧；不合协议时返回 None。packaged 是请求带没带包。"""
    codes = PACKAGED_ERROR_CODES if packaged else RUNNER_ERROR_CODES
    frame = load_frame(raw, keys=FRAME_KEYS, codes=codes)
    if frame is None or (frame["status"] == STATUS_SUCCEEDED and not _result_ok(frame, kind)):
        return None
    return cast(RunnerResult, frame)


# ------------------------------------------------------------------ 映射成响应


def _clip_bytes(text: str, limit: int) -> str:
    raw = text.encode("utf-8", errors="replace")
    return raw[:limit].decode("utf-8", errors="ignore")


def _preview(
    target: executor_pb2.StreamPreview, capture: StreamCapture, redactor: Redactor
) -> None:
    text = redactor.redact(capture["text"])
    target.text = utf8_text(text[:STREAM_PREVIEW_BYTES])
    target.truncated = capture["truncated"] or len(text) > STREAM_PREVIEW_BYTES
    target.total_bytes = capture["total_bytes"]


def _empty_streams(response: executor_pb2.ExecuteResponse) -> None:
    response.stdout.SetInParent()
    response.stderr.SetInParent()


def _copy_error(
    response: executor_pb2.ExecuteResponse, error: RunnerFailure, redactor: Redactor
) -> None:
    """错误信息先脱敏后截断；error_type 只在 CODE_ERROR 时填。"""
    message = redactor.redact(error["message"])
    response.error_message = utf8_text(message[:ERROR_MESSAGE_MAX_CHARS])
    response.error_traceback = _clip_bytes(redactor.redact(error["traceback"]), TRACEBACK_MAX_BYTES)
    if error["code"] == CODE_ERROR:
        response.error_type = utf8_text(redactor.redact(error["type"])[:ERROR_TYPE_MAX_CHARS])


def _parameter(info: ParameterInfo, redactor: Redactor) -> executor_pb2.Parameter:
    parameter = executor_pb2.Parameter(
        name=utf8_text(redactor.redact(info["name"])),
        keyword_only=info["keyword_only"],
        has_default=info["has_default"],
        description=utf8_text(redactor.redact(info.get("description", ""))),
    )
    if "default" in info:
        parameter.default_json = dumps_compact(redactor.redact_json(info["default"]))
    if "schema" in info:
        parameter.schema_json = dumps_compact(redactor.redact_json(info["schema"]))
    return parameter


def _analysis(info: AnalysisInfo, redactor: Redactor) -> executor_pb2.Analysis:
    return executor_pb2.Analysis(
        found=info["found"],
        is_async=info["is_async"],
        parameters=[_parameter(item, redactor) for item in info["parameters"]],
        takes_ctx=info["takes_ctx"],
        has_var_args=info["has_var_args"],
        has_positional_only=info["has_positional_only"],
        summary=utf8_text(redactor.redact(info["summary"])),
    )


def failure_response(
    code: str,
    *,
    duration_ms: int = 0,
    frame: RunnerResult | None = None,
    redactor: Redactor = NO_REDACTION,
) -> executor_pb2.ExecuteResponse:
    """executor 判定的失败。有合规的结果帧时带上它的流预览；帧里是同一个错误码时用它的消息。

    带了结果帧就要给这次执行的脱敏名单。
    """
    response = executor_pb2.ExecuteResponse(
        status=executor_pb2.EXECUTION_STATUS_FAILED,
        error_code=code,
        error_message=MESSAGES.get(code, ""),
        duration_ms=duration_ms,
    )
    _empty_streams(response)
    if frame is None:
        return response
    _preview(response.stdout, frame["stdout"], redactor)
    _preview(response.stderr, frame["stderr"], redactor)
    error = frame["error"]
    if error is not None and error["code"] == code:
        _copy_error(response, error, redactor)
    return response


def response_from_frame(
    frame: RunnerResult, *, duration_ms: int, redactor: Redactor
) -> executor_pb2.ExecuteResponse:
    """运行器判定的结果：成功，或者 CODE_ERROR、TIMEOUT 这类运行器给的错误码。"""
    response = executor_pb2.ExecuteResponse(duration_ms=duration_ms)
    _empty_streams(response)
    _preview(response.stdout, frame["stdout"], redactor)
    _preview(response.stderr, frame["stderr"], redactor)
    error = frame["error"]
    if error is not None:
        response.status = executor_pb2.EXECUTION_STATUS_FAILED
        response.error_code = error["code"]
        _copy_error(response, error, redactor)
        return response
    response.status = executor_pb2.EXECUTION_STATUS_SUCCEEDED
    if frame["output"] is not None:
        response.output_json = dumps_compact(redactor.redact_json(frame["output"]))
    if frame["analysis"] is not None:
        response.analysis.CopyFrom(_analysis(frame["analysis"], redactor))
    return response
