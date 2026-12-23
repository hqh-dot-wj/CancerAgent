"""把一次子进程运行的观察结果整理成结果帧（5.4、5.7）。纯函数，不碰进程。

先看运行器自己的判定（超时、输出超限时杀了进程组，或者子进程没能起），再看子进程交回来的消息，
最后看退出状态。
脚本（store-v1.md 8.2）没有返回值：自己退出就算成功，退出码不是 0 也一样，被信号终止才算失败。
包、工作区不合规的失败由运行器自己报（rejected），子进程报不出这些错误码。
子进程交回来的消息不可信（用户代码和写消息的代码在同一个进程里），按协议重查：
返回值再走一遍 encode_output，错误码只认运行器判定的六个。
错误的类名、消息、traceback 和 stdout、stderr 的预览，出帧前统一去掉 NUL，
先脱敏后截断（第 7 节）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from runner import analyze, tracebacks
from runner.bundle import BundleError
from runner.channel import (
    STATUS_FAILED,
    STATUS_SETUP_FAILED,
    STATUS_STARTED,
    STATUS_SUCCEEDED,
    SetupError,
)
from runner.jsonsafe import ValueProblem, clean_text, clip_chars, encode_output, loads_strict
from runner.protocol import (
    CODE_ERROR,
    ERROR_MESSAGE_MAX_CHARS,
    ERROR_TYPE_MAX_CHARS,
    KIND_ANALYZE,
    KIND_SCRIPT,
    MEMORY_LIMIT,
    OUTPUT_INVALID,
    PROTOCOL_VERSION,
    RESOURCE_LIMIT,
    RUNNER_ERROR_CODES,
    TIMEOUT,
    AnalysisInfo,
    ChangeInfo,
    RunnerFailure,
    RunnerKind,
    RunnerLimits,
    RunnerResult,
)
from runner.redact import NO_REDACTION, Redactor
from runner.streams import StreamBuffer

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
    # 运行器杀进程组的原因：TIMEOUT 或 OUTPUT_TOO_LARGE；没能起子进程时是 RESOURCE_LIMIT
    kill_code: str | None = None
    kill_message: str = ""
    exit_code: int | None = None  # 正常退出时的退出码
    exit_signal: str | None = None  # 被信号终止时的信号名，比如 SIGKILL
    cpu_exhausted: bool = False  # 用掉的 CPU 时间到了 RLIMIT_CPU 的软上限


@dataclass(frozen=True, slots=True)
class Verdict:
    output: dict[str, object] | None = None
    error: RunnerFailure | None = None
    analysis: AnalysisInfo | None = None
    exit_code: int | None = None  # 脚本自己退出时的退出码


def _text(value: object, limit: int) -> str:
    return clean_text(clip_chars(value, limit)) if isinstance(value, str) else ""


def _failed(code: str, message: str, *, exit_code: int | None = None) -> Verdict:
    """运行器自己判定的失败。文本在 finish_failure 里统一脱敏、截断。"""
    failure: RunnerFailure = {"code": code, "type": "", "message": message, "traceback": ""}
    return Verdict(error=failure, exit_code=exit_code)


def rejected(problem: BundleError, *, exit_code: int | None = None) -> Verdict:
    """包或工作区不合规。脚本跑完了才发现的（工作区超限），把退出码带上。"""
    return _failed(problem.code, problem.message, exit_code=exit_code)


def finish_failure(failure: RunnerFailure, redactor: Redactor) -> RunnerFailure:
    """出帧前的最后一道：去掉 NUL 和单独的代理字符，先脱敏，后截断。"""
    traceback_text = redactor.redact(clean_text(failure["traceback"]))
    return {
        "code": failure["code"],
        "type": redactor.clip(clean_text(failure["type"]), ERROR_TYPE_MAX_CHARS),
        "message": redactor.clip(clean_text(failure["message"]), ERROR_MESSAGE_MAX_CHARS),
        "traceback": tracebacks.clip_traceback(traceback_text) if traceback_text else "",
    }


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


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _failure(value: object) -> Verdict:
    """子进程报告的失败。整段收下（大小由结果通道的上限管住），出帧前再脱敏、截断。"""
    if not isinstance(value, dict):
        return _failed(OUTPUT_INVALID, PROTOCOL_VIOLATION)
    code = value.get("code")
    if not isinstance(code, str) or code not in RUNNER_ERROR_CODES:
        return _failed(OUTPUT_INVALID, PROTOCOL_VIOLATION)
    failure: RunnerFailure = {
        "code": code,
        "type": _string(value.get("type")),
        "message": _string(value.get("message")),
        "traceback": _string(value.get("traceback")),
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


def _judge_script(watch: Watch) -> Verdict:
    """隔离设好以后脚本才开始跑：没报 started 就退出，是运行器这边的问题。"""
    data = _message(watch.message)
    status = data.get("status") if data is not None else None
    if data is None or status != STATUS_STARTED:
        reason = _text(data.get("message"), ERROR_MESSAGE_MAX_CHARS) if data is not None else ""
        raise SetupError(reason or "子进程还没开始跑脚本就退出了")
    if watch.exit_code is None:
        return _failed(*classify_exit(watch))
    return Verdict(exit_code=watch.exit_code)


def judge(kind: RunnerKind, watch: Watch, limits: RunnerLimits) -> Verdict:
    if watch.kill_code is not None:
        return _failed(watch.kill_code, watch.kill_message)
    if kind == KIND_SCRIPT:
        return _judge_script(watch)
    if watch.message:
        return judge_message(kind, watch.message, limits["output_bytes"])
    return _failed(*classify_exit(watch))


def build_frame(
    kind: RunnerKind, watch: Watch, limits: RunnerLimits, redactor: Redactor = NO_REDACTION
) -> RunnerResult:
    """结果帧；子进程报告隔离设不上时抛 SetupError，不出帧。"""
    return frame_of(judge(kind, watch, limits), watch, redactor)


def frame_of(verdict: Verdict, watch: Watch, redactor: Redactor) -> RunnerResult:
    """把判定和两路输出合成结果帧。

    返回值不在这里脱敏：它不截断，executor 返回前对它整体脱敏一遍。
    """
    status: Literal["succeeded", "failed"] = "failed" if verdict.error else "succeeded"
    error = finish_failure(verdict.error, redactor) if verdict.error is not None else None
    return {
        "v": PROTOCOL_VERSION,
        "status": status,
        "output": verdict.output,
        "error": error,
        "stdout": watch.stdout.capture(redactor),
        "stderr": watch.stderr.capture(redactor),
        "analysis": verdict.analysis,
    }


def script_frame(
    verdict: Verdict,
    watch: Watch,
    redactor: Redactor,
    *,
    changes: list[ChangeInfo],
    snapshot_bytes: int,
) -> RunnerResult:
    """脚本的结果帧：多出退出码、工作区的变化，和后面那块快照的长度。"""
    frame = frame_of(verdict, watch, redactor)
    frame["exit_code"] = verdict.exit_code
    frame["changes"] = changes
    frame["blocks"] = {"workspace": snapshot_bytes}
    return frame
