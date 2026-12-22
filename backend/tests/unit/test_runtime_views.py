"""运行和步骤的行转成接口模型、按库里的结果合成终态事件（docs/design/agent-v1.md 第 6.1、8 节），
变量池的预览（第 17 节）。

不连数据库：行对象在内存里构造。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.agent.dsl import VarType
from app.agent.enums import AgentKind
from app.runtime.engine.events import (
    PREVIEW_MAX_BYTES,
    PREVIEW_MAX_CHARS,
    RunEndData,
    RunErrorData,
    RunEventName,
)
from app.runtime.engine.steps import TRUNCATED_KEY, TRUNCATED_TEXT_KEY
from app.runtime.enums import DebugMode, RunErrorCode, RunStatus, StepStatus
from app.runtime.tables import RunStepTable, RunTable
from app.runtime.views import (
    io_preview,
    run_out,
    step_detail_out,
    step_out,
    terminal_event,
    variables_out,
)
from tests.helpers.agent_seed import make_snapshot
from tests.helpers.runtime_fakes import ENGINE_SYS, graph_of

pytestmark = pytest.mark.unit

CREATED = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
STARTED = CREATED + timedelta(seconds=1)
ENDED = STARTED + timedelta(seconds=3)


def _run(**overrides: Any) -> RunTable:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "agent_id": uuid.uuid4(),
        "agent_version_id": None,
        "kind": AgentKind.CHAT.value,
        "debug": True,
        "debug_session_id": uuid.uuid4(),
        "debug_mode": DebugMode.FULL.value,
        "created_by": "usr_a",
        "status": RunStatus.SUCCEEDED.value,
        "inputs": {"query": "你好", "files": []},
        "answer": "完整回答",
        "outputs": None,
        "state": {},
        "usage": {},
        "created_at": CREATED,
        "started_at": STARTED,
        "ended_at": ENDED,
    }
    values.update(overrides)
    return RunTable(**values)


def _step(**overrides: Any) -> RunStepTable:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "run_id": uuid.uuid4(),
        "node_id": "agent",
        "node_type": "agent",
        "parent_step_id": None,
        "iteration_index": None,
        "attempt": 1,
        "status": StepStatus.SUCCEEDED.value,
        "input": {"query": "你好"},
        "output": {"text": "完整回答"},
        "detail": None,
        "error_code": None,
        "error_message": None,
        "usage": {"input_tokens": 7, "output_tokens": 3},
        "started_at": STARTED,
        "ended_at": STARTED + timedelta(milliseconds=1500),
    }
    values.update(overrides)
    return RunStepTable(**values)


PENDING_FORM = {
    "kind": "human_input",
    "item_id": "p1",
    "node_id": "ask",
    "step_id": "s1",
    "created_at": STARTED.isoformat(),
    "deadline_at": (STARTED + timedelta(minutes=30)).isoformat(),
    "form": {"title": "补充信息", "content": "请填写", "actions": [{"id": "ok", "label": "提交"}]},
}


def test_run_out_reads_usage_error_and_pending() -> None:
    pending = [PENDING_FORM]
    row = _run(
        status=RunStatus.FAILED.value,
        usage={"input_tokens": 10, "output_tokens": 2, "cost_cny": "0.0300", "future_key": 1},
        error_code="SOMETHING_NEW",
        error_message="出错了",
        error_node_id="agent",
        state={"snapshot": {"ignored": True}, "pending": pending},
    )
    out = run_out(row)
    assert (out.usage.input_tokens, out.usage.output_tokens) == (10, 2)
    # 以后的版本写进库里的错误码，这个版本不认识时按 INTERNAL_ERROR
    assert out.error is not None
    assert (out.error.code, out.error.message, out.error.node_id) == (
        RunErrorCode.INTERNAL_ERROR,
        "出错了",
        "agent",
    )
    assert out.mode == DebugMode.FULL
    assert out.elapsed_ms == 3000
    assert [item.item_id for item in out.pending] == ["p1"]
    # state.pending 结构不对时不让详情接口失败
    broken = run_out(_run(state={"pending": [{"kind": "unknown"}]}))
    assert broken.pending == []


def test_run_out_prefers_active_ms_and_maps_interrupted() -> None:
    row = _run(status=RunStatus.INTERRUPTED.value, usage={"active_ms": 1200}, error_code=None)
    out = run_out(row)
    assert out.elapsed_ms == 1200
    assert out.error is not None
    assert out.error.code == RunErrorCode.INTERRUPTED
    running = run_out(_run(status=RunStatus.RUNNING.value, ended_at=None))
    assert running.elapsed_ms is None
    assert running.error is None


def test_io_preview_cuts_each_value_like_node_end() -> None:
    assert io_preview(None) is None
    small = {"a": [1, 2, 3], "n": 3}
    assert io_preview(small) == small
    long_text = {"text": "字" * (PREVIEW_MAX_CHARS + 5), "n": 1}
    assert io_preview(long_text) == {"text": "字" * PREVIEW_MAX_CHARS, "n": 1}
    big = io_preview({"items": ["字" * 100] * PREVIEW_MAX_BYTES})
    assert isinstance(big["items"], str)
    assert len(big["items"].encode("utf-8")) <= PREVIEW_MAX_BYTES
    # 超出上限时库里存的是截断的 JSON 文本，预览取这段文本
    stored = {TRUNCATED_KEY: True, TRUNCATED_TEXT_KEY: '{"text":"' + "字" * PREVIEW_MAX_CHARS}
    cut = io_preview(stored)
    assert isinstance(cut, str)
    assert len(cut) == PREVIEW_MAX_CHARS


def test_step_views_carry_tokens_elapsed_and_truncation() -> None:
    plain = step_out(_step())
    assert (plain.tokens.input, plain.tokens.output) == (7, 3)
    assert plain.elapsed_ms == 1500
    assert plain.output_preview == {"text": "完整回答"}
    truncated = {TRUNCATED_KEY: True, TRUNCATED_TEXT_KEY: '{"text":"前 64 KiB'}
    detail = step_detail_out(_step(output=truncated, error_code="MODEL_TIMEOUT"))
    assert detail.output_truncated is True
    assert detail.input_truncated is False
    assert detail.error is not None
    assert detail.error.code == "MODEL_TIMEOUT"


def test_terminal_event_for_succeeded_chat_run() -> None:
    row = _run(usage={"input_tokens": 4, "output_tokens": 6, "active_ms": 900})
    event = terminal_event(row)
    assert event is not None
    assert event.name == RunEventName.RUN_END
    assert event.event_id == f"{round(ENDED.timestamp() * 1000)}-0"
    assert isinstance(event.data, RunEndData)
    assert (event.data.status, event.data.answer, event.data.outputs) == (
        "succeeded",
        "完整回答",
        None,
    )
    assert (event.data.usage.input_tokens, event.data.elapsed_ms) == (4, 900)


def test_terminal_event_for_task_and_cancelled_runs() -> None:
    task = terminal_event(_run(kind=AgentKind.TASK.value, answer=None, outputs={"text": "结果"}))
    assert task is not None
    assert isinstance(task.data, RunEndData)
    assert task.data.outputs == {"text": "结果"}
    cancelled = terminal_event(_run(status=RunStatus.CANCELLED.value, answer=None))
    assert cancelled is not None
    assert isinstance(cancelled.data, RunEndData)
    assert cancelled.data.status == "cancelled"


@pytest.mark.parametrize(
    ("status", "code", "expected_status", "retryable"),
    [
        (RunStatus.FAILED, RunErrorCode.REPUBLISH_REQUIRED, "failed", False),
        (RunStatus.FAILED, RunErrorCode.MODEL_UNAVAILABLE, "failed", True),
        (RunStatus.INTERRUPTED, RunErrorCode.INTERRUPTED, "interrupted", True),
    ],
)
def test_terminal_event_for_failed_and_interrupted_runs(
    status: RunStatus, code: RunErrorCode, expected_status: str, retryable: bool
) -> None:
    row = _run(status=status.value, error_code=code.value, error_message="原因", answer=None)
    event = terminal_event(row)
    assert event is not None
    assert event.name == RunEventName.RUN_ERROR
    assert isinstance(event.data, RunErrorData)
    assert (event.data.status, event.data.code, event.data.retryable) == (
        expected_status,
        code,
        retryable,
    )


@pytest.mark.parametrize("status", [RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.PAUSED])
def test_no_terminal_event_while_the_run_is_open(status: RunStatus) -> None:
    assert terminal_event(_run(status=status.value, ended_at=None)) is None


# ---------------------------------------------------------------- 变量池


def _variables_snapshot() -> Any:
    graph = graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start"},
            {"id": "t", "type": "template", "config": {"template": "{{#start.query#}}"}},
            {"id": "answer", "type": "answer", "config": {"text": "{{#t.output#}}"}},
        ],
        [("start", "t"), ("t", "answer")],
        conversation=[
            {"name": "topic", "type": "string"},
            {"name": "count", "type": "number"},
        ],
    )
    return make_snapshot(graph, published_by="usr_a")


def _shown(items: list[Any]) -> list[tuple[str, Any, Any, bool]]:
    return [(item.name, item.type, item.value, item.truncated) for item in items]


def test_variables_follow_the_declarations_with_types_from_the_snapshot() -> None:
    long_text = "字" * (PREVIEW_MAX_CHARS + 1)
    pool = {
        "t": {"output": long_text, "extra": 1},
        "conv": {"count": 2, "topic": "报销", "gone": True},
        "start": {"files": [], "query": "你好"},
        "sys": dict(reversed(list(ENGINE_SYS.items()))),
    }
    out = variables_out(_run(state={"pool": pool}), _variables_snapshot())
    assert [item.name for item in out.sys] == list(ENGINE_SYS)
    assert out.sys[0].type == VarType.STRING
    # 声明过的按声明的顺序；快照里没声明的类型为 null，排在最后
    assert _shown(out.conv) == [
        ("topic", VarType.STRING, "报销", False),
        ("count", VarType.NUMBER, 2, False),
        ("gone", None, True, False),
    ]
    assert list(out.nodes) == ["start", "t"]
    assert _shown(out.nodes["start"]) == [
        ("query", VarType.STRING, "你好", False),
        ("files", VarType.ARRAY_FILE, [], False),
    ]
    assert _shown(out.nodes["t"]) == [
        ("output", VarType.STRING, "字" * PREVIEW_MAX_CHARS, True),
        ("extra", None, 1, False),
    ]


def test_variable_values_are_cut_like_step_previews() -> None:
    big = ["字" * 100] * PREVIEW_MAX_BYTES
    exact = "字" * PREVIEW_MAX_CHARS
    pool = {"t": {"output": exact, "items": big, "small": {"a": [1]}}}
    out = variables_out(_run(state={"pool": pool}), None)
    shown = {item.name: item for item in out.nodes["t"]}
    assert (shown["output"].value, shown["output"].truncated) == (exact, False)
    assert isinstance(shown["items"].value, str)
    assert len(shown["items"].value.encode("utf-8")) <= PREVIEW_MAX_BYTES
    assert shown["items"].truncated is True
    assert (shown["small"].value, shown["small"].truncated) == ({"a": [1]}, False)
    # 快照不在了只认得 sys
    assert {item.type for item in out.nodes["t"]} == {None}


@pytest.mark.parametrize(
    "state",
    [{}, {"pool": None}, {"pool": []}, {"pool": {"t": "坏的", "sys": None}}],
)
def test_variables_are_empty_until_the_pool_is_stored(state: dict[str, Any]) -> None:
    out = variables_out(_run(state=state), _variables_snapshot())
    assert (out.sys, out.conv, out.nodes) == ([], [], {})
