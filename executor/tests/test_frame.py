"""结果帧的校验和映射（5.4）：帧只当数据，不合协议就是 None（执行流程里算 RUNNER_ERROR）。"""

from __future__ import annotations

import json

import pytest

from app.frame import (
    FRAME_MAX_BYTES,
    MESSAGES,
    failure_response,
    parse_frame,
    response_from_frame,
)
from app.generated.executor.v1 import executor_pb2
from app.sandbox.fake import EMPTY_ANALYSIS, failure_frame, success_frame
from runner.protocol import (
    ERROR_MESSAGE_MAX_CHARS,
    OUTPUT_MAX_BYTES,
    STREAM_PREVIEW_BYTES,
    TRACEBACK_MAX_BYTES,
)


def _frame(**overrides: object) -> bytes:
    frame = json.loads(success_frame({"ok": True}))
    frame.update(overrides)
    return json.dumps(frame).encode()


def test_frame_cap_covers_worst_case_escaping() -> None:
    assert FRAME_MAX_BYTES > OUTPUT_MAX_BYTES * 3
    assert FRAME_MAX_BYTES < 8 * 1024 * 1024


def test_success_frame_maps_to_response() -> None:
    raw = success_frame({"answer": 42, "名字": "值"}, stdout="hello\n")
    frame = parse_frame(raw, "code")
    assert frame is not None
    response = response_from_frame(frame, duration_ms=12)
    assert response.status == executor_pb2.EXECUTION_STATUS_SUCCEEDED
    assert json.loads(response.output_json) == {"answer": 42, "名字": "值"}
    assert response.stdout.text == "hello\n"
    assert response.HasField("stderr")
    assert response.duration_ms == 12
    assert not response.HasField("analysis")


def test_failure_frame_keeps_runner_code_and_message() -> None:
    frame = parse_frame(failure_frame("CODE_ERROR", "boom", error_type="ValueError"), "code")
    assert frame is not None
    response = response_from_frame(frame, duration_ms=3)
    assert response.status == executor_pb2.EXECUTION_STATUS_FAILED
    assert response.error_code == "CODE_ERROR"
    assert response.error_message == "boom"
    assert response.output_json == b""


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"[]",
        b'{"v": 1}',
        _frame(v=2),
        _frame(v=True),
        _frame(v=1.0),
        _frame(status="maybe"),
        _frame(extra=1),
        _frame(output=[1]),
        _frame(output=None),
        _frame(output={"x": "a\u0000b"}),
        _frame(output={"x": 2**53}),
        _frame(analysis=EMPTY_ANALYSIS),
        _frame(stdout={"text": "", "truncated": False}),
        _frame(stdout={"text": "", "truncated": False, "total_bytes": -1}),
        _frame(error={"code": "CODE_ERROR", "type": "", "message": "", "traceback": ""}),
        _frame(
            status="failed",
            output=None,
            error={"code": "NOPE", "type": "", "message": "", "traceback": ""},
        ),
        b'{"v":1,"status":"succeeded","output":{"x":NaN},"error":null,'
        b'"stdout":{"text":"","truncated":false,"total_bytes":0},'
        b'"stderr":{"text":"","truncated":false,"total_bytes":0},"analysis":null}',
    ],
)
def test_rejects_frames_off_protocol(raw: bytes) -> None:
    assert parse_frame(raw, "code") is None


def test_rejects_output_too_deep_or_too_large() -> None:
    deep: dict[str, object] = {}
    for _ in range(32):
        deep = {"a": deep}
    assert parse_frame(_frame(output=deep), "code") is None
    big = {"blob": "x" * OUTPUT_MAX_BYTES}
    assert parse_frame(_frame(output=big), "code") is None


def test_analyze_frame_needs_analysis_and_no_output() -> None:
    analysis = {
        **EMPTY_ANALYSIS,
        "found": True,
        "parameters": [
            {
                "name": "city",
                "keyword_only": False,
                "has_default": True,
                "default": "北京",
                "schema": {"type": "string"},
                "description": "城市",
            }
        ],
        "summary": "查天气",
    }
    raw = success_frame(None, analysis=analysis)
    frame = parse_frame(raw, "analyze")
    assert frame is not None
    response = response_from_frame(frame, duration_ms=1)
    assert response.analysis.found is True
    parameter = response.analysis.parameters[0]
    assert parameter.name == "city"
    assert json.loads(parameter.default_json) == "北京"
    assert json.loads(parameter.schema_json) == {"type": "string"}
    assert parse_frame(raw, "code") is None
    assert parse_frame(success_frame({}), "analyze") is None


def test_previews_and_messages_are_clipped() -> None:
    long_text = "y" * (STREAM_PREVIEW_BYTES + 10)
    frame = json.loads(failure_frame("CODE_ERROR", "m" * (ERROR_MESSAGE_MAX_CHARS + 5)))
    frame["stdout"] = {"text": long_text, "truncated": False, "total_bytes": len(long_text)}
    frame["error"]["traceback"] = "t" * (TRACEBACK_MAX_BYTES + 5)
    parsed = parse_frame(json.dumps(frame).encode(), "code")
    assert parsed is not None
    response = response_from_frame(parsed, duration_ms=1)
    assert len(response.stdout.text) == STREAM_PREVIEW_BYTES
    assert response.stdout.truncated is True
    assert response.stdout.total_bytes == len(long_text)
    assert len(response.error_message) == ERROR_MESSAGE_MAX_CHARS
    assert len(response.error_traceback) == TRACEBACK_MAX_BYTES


def test_lone_surrogates_in_previews_are_replaced() -> None:
    raw = (
        b'{"v":1,"status":"failed","output":null,'
        b'"error":{"code":"CODE_ERROR","type":"","message":"bad \\ud800","traceback":""},'
        b'"stdout":{"text":"x\\udc00","truncated":false,"total_bytes":2},'
        b'"stderr":{"text":"","truncated":false,"total_bytes":0},"analysis":null}'
    )
    frame = parse_frame(raw, "code")
    assert frame is not None
    response = response_from_frame(frame, duration_ms=1)
    assert response.stdout.text == "x?"
    assert response.error_message == "bad ?"
    response.SerializeToString()


def test_failure_response_uses_executor_message_unless_frame_has_same_code() -> None:
    plain = failure_response("RUNNER_ERROR")
    assert plain.status == executor_pb2.EXECUTION_STATUS_FAILED
    assert plain.error_message == MESSAGES["RUNNER_ERROR"]
    assert plain.HasField("stdout")
    frame = parse_frame(failure_frame("MEMORY_LIMIT", "runner says"), "code")
    assert frame is not None
    same = failure_response("MEMORY_LIMIT", duration_ms=5, frame=frame)
    assert same.error_message == "runner says"
    assert same.duration_ms == 5
    other = failure_response("RUNNER_ERROR", frame=frame)
    assert other.error_message == MESSAGES["RUNNER_ERROR"]
