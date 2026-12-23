"""结果帧的整理（5.4、5.7）：子进程交回来的消息不可信，按协议重查；没有消息时按退出状态判定。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from runner import runner
from runner.channel import SetupError
from runner.outcome import Watch, build_frame, classify_exit
from runner.protocol import (
    CODE_ERROR,
    ERROR_MESSAGE_MAX_CHARS,
    MEMORY_LIMIT,
    OUTPUT_INVALID,
    OUTPUT_TOO_LARGE,
    RESOURCE_LIMIT,
    TIMEOUT,
    TRACEBACK_MAX_BYTES,
    RunnerKind,
    RunnerLimits,
)
from runner.streams import StreamBuffer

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
