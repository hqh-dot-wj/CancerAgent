"""结果帧的整理（5.4、5.7）：子进程交回来的消息不可信，按协议重查；没有消息时按退出状态判定。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from runner import runner
from runner.bundle import BundleError
from runner.channel import SetupError
from runner.jsonsafe import ELLIPSIS
from runner.outcome import Watch, build_frame, classify_exit, judge, rejected, script_frame
from runner.protocol import (
    BUNDLE_ERROR_CODES,
    CODE_ERROR,
    ERROR_MESSAGE_MAX_CHARS,
    MEMORY_LIMIT,
    OUTPUT_INVALID,
    OUTPUT_TOO_LARGE,
    RESOURCE_LIMIT,
    TIMEOUT,
    TRACEBACK_MAX_BYTES,
    WORKSPACE_TOO_LARGE,
    RunnerKind,
    RunnerLimits,
)
from runner.redact import MARKER, Redactor
from runner.streams import StreamBuffer
from tests.redaction_support import FRAGMENT_MAX_CHARS, LONG_SECRET, SECRET, longest_fragment

LIMITS: RunnerLimits = {
    "timeout_ms": 1000,
    "memory_mb": 256,
    "output_bytes": 1024,
    "stream_bytes": 16,
    "stream_total_bytes": 64,
}
FRAME_KEYS = {"v", "status", "output", "error", "stdout", "stderr", "analysis"}


def _watch(message: object = b"", **fields: Any) -> Watch:
    raw = message if isinstance(message, bytes) else json.dumps(message).encode()
    watch = Watch(StreamBuffer(LIMITS["stream_bytes"]), StreamBuffer(LIMITS["stream_bytes"]), raw)
    for name, value in fields.items():
        setattr(watch, name, value)
    return watch


def _frame(watch: Watch, kind: RunnerKind = "code") -> dict[str, Any]:
    frame = build_frame(kind, watch, LIMITS)
    assert set(frame) == FRAME_KEYS
    return dict(frame)


def _error(watch: Watch, kind: RunnerKind = "code") -> dict[str, Any]:
    frame = _frame(watch, kind)
    assert frame["status"] == "failed"
    assert frame["output"] is None
    error = frame["error"]
    assert isinstance(error, dict)
    return error


def test_success_frame_carries_output_and_streams() -> None:
    watch = _watch({"status": "succeeded", "output": {"x": 1}})
    watch.stdout.feed(b"hello\n")
    watch.stderr.feed(b"e" * 20)
    frame = _frame(watch)
    assert frame["status"] == "succeeded"
    assert frame["output"] == {"x": 1}
    assert frame["error"] is None
    assert frame["analysis"] is None
    assert frame["stdout"] == {"text": "hello\n", "truncated": False, "total_bytes": 6}
    assert frame["stderr"] == {"text": "e" * 16, "truncated": True, "total_bytes": 20}


def test_kill_reason_wins_over_any_message() -> None:
    watch = _watch({"status": "succeeded", "output": {}}, kill_code=TIMEOUT, kill_message="超时")
    assert _error(watch) == {"code": TIMEOUT, "type": "", "message": "超时", "traceback": ""}


def test_failure_message_is_cleaned_and_clipped() -> None:
    error = {
        "code": RESOURCE_LIMIT,
        "type": "OSError",
        "message": "x\u0000" * ERROR_MESSAGE_MAX_CHARS,
        "traceback": "line\n" * TRACEBACK_MAX_BYTES,
    }
    result = _error(_watch({"status": "failed", "error": error}))
    assert result["code"] == RESOURCE_LIMIT
    assert len(result["message"]) == ERROR_MESSAGE_MAX_CHARS
    assert "\u0000" not in result["message"]
    assert len(result["traceback"].encode()) <= TRACEBACK_MAX_BYTES


@pytest.mark.parametrize(
    "message",
    [
        b"",
        b"not json",
        b'{"status": "succeeded", "output": NaN}',
        b"\xff",
        [1, 2],
        {"status": "done"},
        {"status": "failed", "error": "boom"},
        {"status": "failed", "error": {"code": "SANDBOX_ERROR"}},
        {"status": "failed", "error": {"code": 1}},
        {"status": "succeeded", "output": [1]},
        {"status": "succeeded"},
        {"status": "succeeded", "output": {"x": "\u0000"}},
    ],
)
def test_malformed_messages_are_output_invalid(message: object) -> None:
    watch = _watch(message, exit_code=0)
    expected = CODE_ERROR if message == b"" else OUTPUT_INVALID
    assert _error(watch)["code"] == expected


def test_forged_output_is_still_checked_for_size() -> None:
    watch = _watch({"status": "succeeded", "output": {"x": "a" * LIMITS["output_bytes"]}})
    assert _error(watch)["code"] == OUTPUT_TOO_LARGE


def test_setup_failure_raises_instead_of_framing() -> None:
    with pytest.raises(SetupError, match="seccomp"):
        build_frame("code", _watch({"status": "setup_failed", "message": "seccomp"}), LIMITS)


def test_analysis_frame() -> None:
    analysis = {
        "found": True,
        "is_async": False,
        "parameters": [],
        "takes_ctx": False,
        "has_var_args": False,
        "has_positional_only": False,
        "summary": "",
    }
    frame = _frame(_watch({"status": "succeeded", "analysis": analysis}), "analyze")
    assert frame["status"] == "succeeded"
    assert frame["analysis"] == analysis
    assert frame["output"] is None


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"exit_code": 3}, CODE_ERROR),
        ({"exit_signal": "SIGKILL"}, MEMORY_LIMIT),
        ({"exit_signal": "SIGKILL", "cpu_exhausted": True}, TIMEOUT),
        ({"exit_signal": "SIGXCPU"}, TIMEOUT),
        ({"exit_signal": "SIGXFSZ"}, RESOURCE_LIMIT),
        ({"exit_signal": "SIGSEGV"}, CODE_ERROR),
    ],
)
def test_exit_status_without_a_message(fields: dict[str, Any], code: str) -> None:
    watch = _watch(**fields)
    assert classify_exit(watch)[0] == code
    assert _error(watch)["code"] == code


def test_exit_code_is_in_the_message() -> None:
    assert "3" in classify_exit(_watch(exit_code=3))[1]


def test_encoded_frame_is_one_line() -> None:
    frame = build_frame("code", _watch({"status": "succeeded", "output": {"s": "a\nb"}}), LIMITS)
    data = runner.encode_frame(frame)
    assert data.endswith(b"\n")
    assert data.count(b"\n") == 1
    assert json.loads(data) == frame


# ---------------------------------------------------------------- 脱敏（第 7 节）


def _redacted_error(error: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
    redactor = Redactor(secrets)
    watch = Watch(
        StreamBuffer(LIMITS["stream_bytes"], redactor.max_bytes),
        StreamBuffer(LIMITS["stream_bytes"], redactor.max_bytes),
        json.dumps({"status": "failed", "error": error}).encode(),
    )
    frame = build_frame("code", watch, LIMITS, redactor)
    assert frame["error"] is not None
    return dict(frame["error"])


def test_frame_redacts_type_message_traceback_and_streams() -> None:
    redactor = Redactor([SECRET])
    error = {"code": CODE_ERROR, "type": SECRET, "message": f"m {SECRET}", "traceback": SECRET}
    watch = Watch(
        StreamBuffer(64, redactor.max_bytes),
        StreamBuffer(64, redactor.max_bytes),
        json.dumps({"status": "failed", "error": error}).encode(),
    )
    watch.stdout.feed(f"out {SECRET}".encode())
    watch.stderr.feed(f"err {SECRET}".encode())
    frame = build_frame("code", watch, LIMITS, redactor)
    assert frame["error"] == {
        "code": CODE_ERROR,
        "type": MARKER,
        "message": f"m {MARKER}",
        "traceback": f"{MARKER}\n",
    }
    assert frame["stdout"]["text"] == f"out {MARKER}"
    assert frame["stderr"]["text"] == f"err {MARKER}"


@pytest.mark.parametrize("before", [1, len(LONG_SECRET) // 2, len(LONG_SECRET) - 1])
def test_message_cut_never_shows_the_head_of_a_secret(before: int) -> None:
    padding = "x" * (ERROR_MESSAGE_MAX_CHARS - len(ELLIPSIS) - before)
    message = padding + LONG_SECRET + "y" * 100
    error = {"code": CODE_ERROR, "type": "ValueError", "message": message, "traceback": ""}
    result = _redacted_error(error, [LONG_SECRET])
    assert len(result["message"]) <= ERROR_MESSAGE_MAX_CHARS
    assert longest_fragment(result["message"], LONG_SECRET) <= FRAGMENT_MAX_CHARS


@pytest.mark.parametrize("before", [1, len(LONG_SECRET) // 2, len(LONG_SECRET) - 1])
def test_traceback_cut_never_shows_the_head_of_a_secret(before: int) -> None:
    """traceback 的两处截断：每行的字符上限，和总字节数（从前往后去掉整行）。"""
    long_line = "x" * (1000 - 1 - before) + LONG_SECRET + "y" * 100
    many_lines = (LONG_SECRET + "\n") * TRACEBACK_MAX_BYTES
    for traceback_text in (long_line, many_lines):
        error = {"code": CODE_ERROR, "type": "", "message": "", "traceback": traceback_text}
        result = _redacted_error(error, [LONG_SECRET])
        assert len(result["traceback"].encode()) <= TRACEBACK_MAX_BYTES
        assert longest_fragment(result["traceback"], LONG_SECRET) <= FRAGMENT_MAX_CHARS


def test_runner_messages_are_redacted_too() -> None:
    """运行器自己写的消息（比如带了返回值里的路径）也过一遍。"""
    redactor = Redactor([SECRET])
    watch = Watch(
        StreamBuffer(16), StreamBuffer(16), b"", kill_code=TIMEOUT, kill_message=f"超时 {SECRET}"
    )
    frame = build_frame("code", watch, LIMITS, redactor)
    assert frame["error"] is not None
    assert frame["error"]["message"] == f"超时 {MARKER}"


# ---------------------------------------------------------------- 脚本（store-v1.md 8.2）

STARTED = {"status": "started"}


def test_script_outcome_is_the_exit_code() -> None:
    """自己退出就算成功：退出码不是 0 由调用方看，不算执行失败。"""
    for code in (0, 1, 3, 120):
        verdict = judge("script", _watch(STARTED, exit_code=code), LIMITS)
        assert (verdict.error, verdict.exit_code) == (None, code)


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"exit_signal": "SIGKILL"}, MEMORY_LIMIT),
        ({"exit_signal": "SIGKILL", "cpu_exhausted": True}, TIMEOUT),
        ({"exit_signal": "SIGXCPU"}, TIMEOUT),
        ({"exit_signal": "SIGXFSZ"}, RESOURCE_LIMIT),
        ({"exit_signal": "SIGSEGV"}, CODE_ERROR),
        ({"kill_code": TIMEOUT, "kill_message": "超时"}, TIMEOUT),
        ({"kill_code": OUTPUT_TOO_LARGE, "exit_code": 0}, OUTPUT_TOO_LARGE),
    ],
)
def test_script_that_did_not_finish(fields: dict[str, Any], code: str) -> None:
    verdict = judge("script", _watch(STARTED, **fields), LIMITS)
    assert verdict.error is not None
    assert (verdict.error["code"], verdict.exit_code) == (code, None)


@pytest.mark.parametrize(
    "message",
    [b"", b"nope", {"status": "setup_failed", "message": "seccomp"}, {"status": "succeeded"}],
)
def test_script_that_never_started_is_a_setup_failure(message: object) -> None:
    """隔离设好才报 started：没报就退出，不能当成脚本跑完了。"""
    with pytest.raises(SetupError):
        judge("script", _watch(message, exit_code=0), LIMITS)


def test_script_frame_has_the_extra_keys() -> None:
    watch = _watch(STARTED, exit_code=3)
    watch.stdout.feed(b"done\n")
    frame = script_frame(
        judge("script", watch, LIMITS),
        watch,
        Redactor([]),
        changes=[{"path": "a.txt", "size": 1, "kind": "added"}],
        snapshot_bytes=10,
    )
    assert set(frame) == FRAME_KEYS | {"exit_code", "changes", "blocks"}
    assert (frame["status"], frame["output"], frame["exit_code"]) == ("succeeded", None, 3)
    assert frame["changes"] == [{"path": "a.txt", "size": 1, "kind": "added"}]
    assert frame["blocks"] == {"workspace": 10}
    assert runner.encode_frame(frame).count(b"\n") == 1


def test_rejection_after_the_script_ran_keeps_code_and_streams() -> None:
    """工作区超限是跑完才发现的：退出码和两路输出照样带上，快照和变化没有。"""
    watch = _watch(STARTED, exit_code=0)
    watch.stdout.feed(b"done\n")
    verdict = rejected(BundleError(WORKSPACE_TOO_LARGE, f"文件 {SECRET} 太多"), exit_code=0)
    frame = script_frame(verdict, watch, Redactor([SECRET]), changes=[], snapshot_bytes=0)
    assert (frame["status"], frame["exit_code"]) == ("failed", 0)
    assert frame["error"] is not None
    assert frame["error"]["code"] == WORKSPACE_TOO_LARGE
    assert frame["error"]["message"] == f"文件 {MARKER} 太多"
    assert frame["stdout"]["text"] == "done\n"


def test_children_cannot_report_bundle_errors() -> None:
    """包、工作区的错误码只有运行器自己能报：子进程交回来的当作不合协议。"""
    for code in BUNDLE_ERROR_CODES:
        error = {"code": code, "type": "", "message": "", "traceback": ""}
        assert _error(_watch({"status": "failed", "error": error}))["code"] == OUTPUT_INVALID
