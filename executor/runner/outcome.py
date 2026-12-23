"""把一次子进程运行的观察结果整理成结果帧（5.4、5.7）。纯函数，不碰进程。

先看运行器自己杀没杀进程组（超时、输出超限），再看子进程交回来的消息，最后看退出状态。
子进程交回来的消息不可信（用户代码和写消息的代码在同一个进程里），按协议重查：
返回值再走一遍 encode_output，错误码只认运行器判定的六个，文本截断并去掉 NUL。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from runner import analyze, tracebacks
from runner.channel import STATUS_FAILED, STATUS_SETUP_FAILED, STATUS_SUCCEEDED, SetupError
from runner.jsonsafe import ValueProblem, clean_text, clip_chars, encode_output, loads_strict
from runner.protocol import (
    CODE_ERROR,
    ERROR_MESSAGE_MAX_CHARS,
    KIND_ANALYZE,
    MEMORY_LIMIT,
    OUTPUT_INVALID,
    PROTOCOL_VERSION,
    RESOURCE_LIMIT,
    RUNNER_ERROR_CODES,
    TIMEOUT,
    TRACEBACK_MAX_BYTES,
    AnalysisInfo,
    RunnerFailure,
    RunnerKind,
    RunnerLimits,
    RunnerResult,
)
from runner.streams import StreamBuffer

TYPE_MAX_CHARS = 200
STATUSES = (STATUS_SUCCEEDED, STATUS_FAILED, STATUS_SETUP_FAILED)
SIGNAL_KILL = "SIGKILL"
SIGNAL_CODES = {
    "SIGXCPU": (TIMEOUT, "CPU 时间用完，进程被终止"),
    "SIGXFSZ": (RESOURCE_LIMIT, "写文件超过上限，进程被终止"),
}
PROTOCOL_VIOLATION = "子进程交回的结果不合协议"


@dataclass(slots=True)
class Watch:
    """运行器看到的一次子进程运行。"""

    stdout: StreamBuffer
    stderr: StreamBuffer
    message: bytes = b""  # 结果通道上的全部内容
    kill_code: str | None = None  # 运行器杀进程组的原因：TIMEOUT 或 OUTPUT_TOO_LARGE
    kill_message: str = ""
    exit_code: int | None = None  # 正常退出时的退出码
    exit_signal: str | None = None  # 被信号终止时的信号名，比如 SIGKILL
    cpu_exhausted: bool = False  # 用掉的 CPU 时间到了 RLIMIT_CPU 的软上限


@dataclass(frozen=True, slots=True)
class Verdict:
    output: dict[str, object] | None = None
    error: RunnerFailure | None = None
    analysis: AnalysisInfo | None = None


def _text(value: object, limit: int) -> str:
    return clean_text(clip_chars(value, limit)) if isinstance(value, str) else ""


def _failed(code: str, message: str, error_type: str = "") -> Verdict:
    failure: RunnerFailure = {
        "code": code,
        "type": error_type,
        "message": _text(message, ERROR_MESSAGE_MAX_CHARS),
        "traceback": "",
    }
    return Verdict(error=failure)


def classify_exit(watch: Watch) -> tuple[str, str]:
    """子进程没交回消息就退出了：按退出状态定错误码和消息。"""
    name = watch.exit_signal
    if name is None:
        return CODE_ERROR, f"用户代码没有返回结果就退出了（退出码 {watch.exit_code}）"
    if name == SIGNAL_KILL and watch.cpu_exhausted:
        return TIMEOUT, "CPU 时间用完，进程被终止"
    if name == SIGNAL_KILL:
        return MEMORY_LIMIT, "进程被系统强行终止，多半是内存超限"
    if name in SIGNAL_CODES:
        return SIGNAL_CODES[name]
    return CODE_ERROR, f"进程被信号 {name} 终止"


def _failure(value: object) -> Verdict:
    if not isinstance(value, dict):
        return _failed(OUTPUT_INVALID, PROTOCOL_VIOLATION)
    code = value.get("code")
    if not isinstance(code, str) or code not in RUNNER_ERROR_CODES:
        return _failed(OUTPUT_INVALID, PROTOCOL_VIOLATION)
    # traceback 先按字符粗截一刀，再由 clip_traceback 按字节截
    traceback_text = _text(value.get("traceback"), TRACEBACK_MAX_BYTES)
    failure: RunnerFailure = {
        "code": code,
        "type": _text(value.get("type"), TYPE_MAX_CHARS),
        "message": _text(value.get("message"), ERROR_MESSAGE_MAX_CHARS),
        "traceback": tracebacks.clip_traceback(traceback_text) if traceback_text else "",
    }
    return Verdict(error=failure)


def _succeeded(kind: RunnerKind, data: dict[str, object], output_bytes: int) -> Verdict:
    output = data.get("output")
    try:
        if kind == KIND_ANALYZE:
            return Verdict(analysis=analyze.validate(data.get("analysis"), output_bytes))
        encode_output(output, output_bytes)
    except ValueProblem as problem:
        return _failed(problem.code, problem.message)
    if not isinstance(output, dict):  # encode_output 已经拦下了，这里只为收窄类型
        return _failed(OUTPUT_INVALID, PROTOCOL_VIOLATION)
    return Verdict(output=output)


def _message(raw: bytes) -> dict[str, object] | None:
    try:
        data = loads_strict(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def judge_message(kind: RunnerKind, raw: bytes, output_bytes: int) -> Verdict:
    """按协议检查子进程交回来的消息；子进程报告隔离设不上时抛 SetupError。"""
    data = _message(raw)
    status = data.get("status") if data is not None else None
    if data is None or status not in STATUSES:
        return _failed(OUTPUT_INVALID, PROTOCOL_VIOLATION)
    if status == STATUS_SETUP_FAILED:
        raise SetupError(_text(data.get("message"), ERROR_MESSAGE_MAX_CHARS))
    if status == STATUS_FAILED:
        return _failure(data.get("error"))
    return _succeeded(kind, data, output_bytes)


def judge(kind: RunnerKind, watch: Watch, limits: RunnerLimits) -> Verdict:
    if watch.kill_code is not None:
        return _failed(watch.kill_code, watch.kill_message)
    if watch.message:
        return judge_message(kind, watch.message, limits["output_bytes"])
    return _failed(*classify_exit(watch))


def build_frame(kind: RunnerKind, watch: Watch, limits: RunnerLimits) -> RunnerResult:
    """结果帧；子进程报告隔离设不上时抛 SetupError，不出帧。"""
    verdict = judge(kind, watch, limits)
    status: Literal["succeeded", "failed"] = "failed" if verdict.error else "succeeded"
    return {
        "v": PROTOCOL_VERSION,
        "status": status,
        "output": verdict.output,
        "error": verdict.error,
        "stdout": watch.stdout.capture(),
        "stderr": watch.stderr.capture(),
        "analysis": verdict.analysis,
    }
