"""引擎的 NodeContext、事件出口、步骤的序列化（docs/design/agent-v1.md 第 11.4、14.4、14.5 节）。"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from sqlalchemy.sql.elements import Null

from app.agent.dsl import ConstValue, NodeType, Ref, VarType
from app.agent.enums import AgentKind
from app.core.redis import RunEventStream
from app.runtime.engine.context import (
    HistoryTurn,
    NodeExecutionError,
    PlannedNode,
    RunCancelledError,
    StepUsage,
)
from app.runtime.engine.events import (
    PREVIEW_MAX_BYTES,
    PREVIEW_MAX_CHARS,
    DeltaData,
    NodeStartData,
    RunEventName,
)
from app.runtime.engine.node_context import (
    TRUNCATED_WARNING,
    EngineNodeContext,
    PendingPolicy,
    RunBudget,
    RunScope,
)
from app.runtime.engine.pool import VariablePool
from app.runtime.engine.publisher import EventPublisher, cut_utf8, outputs_preview, preview
from app.runtime.engine.render import RENDER_MAX_CHARS
from app.runtime.engine.steps import (
    TRUNCATED_KEY,
    TRUNCATED_TEXT_KEY,
    clip_json,
    is_truncated,
    usage_json,
)
from app.runtime.engine.streaming import AnswerSequencer, AnswerStream, TextTap
from app.runtime.enums import RunErrorCode
from tests.conftest import FakeAsyncRedis
from tests.helpers.runtime_fakes import (
    FAKE_NOW,
    UnusedModelHub,
    UnusedRetrieval,
    graph_of,
    planned,
    run_meta,
)
from tests.helpers.toolhub_fakes import UnusedToolhub

pytestmark = pytest.mark.unit

HISTORY = (HistoryTurn("一", "1"), HistoryTurn("二", "2"), HistoryTurn("三", "3"))


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Setup:
    """一个 RunScope 和它的出口；node() 给某个节点造 EngineNodeContext。"""

    def __init__(self, *, kind: AgentKind = AgentKind.CHAT, debug: bool = False) -> None:
        self.clock = Clock()
        self.redis = FakeAsyncRedis()
        self.stream = RunEventStream(self.redis)
        self.sent: list[tuple[str, str]] = []
        self.pool = VariablePool()
        self.pool.put("sys", "user_name", "张三")
        self.pool.put("conv", "topic", "旧")
        self.budget = RunBudget(max_tokens=100, deadline=self.clock.now + 30, clock=self.clock)
        self.scope = RunScope(
            meta=run_meta(kind=kind, debug=debug),
            pool=self.pool,
            budget=self.budget,
            history=HISTORY,
            publisher=EventPublisher(self.stream, "run_test"),
            sequencer=AnswerSequencer(("ans",), self._send),
            model_hub=UnusedModelHub(),
            retrieval=UnusedRetrieval(),
            toolhub=UnusedToolhub(),
            pending=PendingPolicy(now=lambda: FAKE_NOW),
            conversation_types={"topic": VarType.STRING, "tags": VarType.ARRAY_STRING},
        )

    async def _send(self, node_id: str, text: str) -> None:
        self.sent.append((node_id, text))

    def node(self, node_type: str = "llm", **extra: Any) -> EngineNodeContext:
        config: dict[str, Any] = {"id": "ans" if node_type == "answer" else "n1", "type": node_type}
        if node_type == "answer":
            config["config"] = {"text": "x"}
        graph = graph_of(self.scope.meta.kind, [config], [])
        target: PlannedNode = planned(graph.nodes[0], self.scope.meta.kind)
        return EngineNodeContext(self.scope, target, step_id="step_1", **extra)

    async def events(self) -> list[tuple[str, dict[str, Any]]]:
        rows = await self.stream.read("run_test", count=100)
        return [(row.event_type, row.data) for row in rows]


# ---------------------------------------------------------------- 取值与渲染


def test_context_exposes_the_run() -> None:
    setup = Setup()
    ctx = setup.node()
    assert ctx.meta is setup.scope.meta
    assert ctx.step_id == "step_1"
    assert ctx.attempt == 1
    assert ctx.model_hub is setup.scope.model_hub
    assert ctx.retrieval is setup.scope.retrieval
    assert ctx.answer_stream() is None


def test_resolve_reads_constants_and_the_pool() -> None:
    ctx = Setup().node()
    assert ctx.resolve(ConstValue(value=[1])) == [1]
    assert ctx.resolve(Ref(ref=("sys", "user_name"))) == "张三"
    assert ctx.resolve(Ref(ref=("missing", "text"))) is None


def test_render_reads_the_pool_and_warns_when_truncated() -> None:
    setup = Setup()
    ctx = setup.node()
    assert ctx.render("你好{{#sys.user_name#}}") == "你好张三"
    assert ctx.warnings == []
    setup.pool.put("llm", "text", "x" * (RENDER_MAX_CHARS + 1))
    assert len(ctx.render("{{#llm.text#}}")) == RENDER_MAX_CHARS
    assert ctx.warnings == [TRUNCATED_WARNING]


@pytest.mark.parametrize(("turns", "expected"), [(2, HISTORY[1:]), (10, HISTORY), (0, ())])
def test_history_gives_the_latest_turns(turns: int, expected: tuple[HistoryTurn, ...]) -> None:
    assert Setup().node().history(turns) == expected


def test_task_runs_have_no_history() -> None:
    assert Setup(kind=AgentKind.TASK).node().history(5) == ()


# ---------------------------------------------------------------- 流式、会话变量、事件


def test_stream_text_goes_into_the_tap() -> None:
    tap = TextTap()
    ctx = Setup().node(tap=tap)
    assert ctx.streams_text()
    ctx.stream_text("一段")
    assert not tap.closed
    quiet = Setup().node()
    assert not quiet.streams_text()
    quiet.stream_text("没人听")


def test_answer_stream_is_handed_over() -> None:
    stream = AnswerStream("llm", "前", "后", TextTap())
    assert Setup().node("answer", stream=stream).answer_stream() is stream


def test_assign_conversation_checks_the_declaration() -> None:
    setup = Setup()
    ctx = setup.node("variable_assigner")
    ctx.assign_conversation("topic", "新")
    ctx.assign_conversation("tags", None)
    assert setup.pool.get("conv", "topic") == "新"
    with pytest.raises(NodeExecutionError) as unknown:
        ctx.assign_conversation("nope", "x")
    assert unknown.value.code == RunErrorCode.OUTPUT_INVALID
    with pytest.raises(NodeExecutionError) as mismatch:
        ctx.assign_conversation("tags", ["a", 1])
    assert mismatch.value.code == RunErrorCode.OUTPUT_INVALID
    assert setup.pool.get("conv", "tags") is None


async def test_answer_deltas_go_through_the_sequencer() -> None:
    setup = Setup()
    await setup.node("answer").emit(RunEventName.DELTA, DeltaData(node_id="ans", text="好"))
    assert setup.sent == [("ans", "好")]
    assert await setup.events() == []


async def test_other_events_are_published_right_away() -> None:
    setup = Setup()
    data = NodeStartData(node_id="n1", node_type=NodeType.LLM, step_id="s", attempt=1)
    await setup.node().emit(RunEventName.NODE_START, data)
    assert [name for name, _data in await setup.events()] == ["node.start"]
    assert setup.sent == []


# ---------------------------------------------------------------- 取消、时间、token、未命中


def test_check_cancelled_follows_the_run() -> None:
    setup = Setup()
    ctx = setup.node()
    ctx.check_cancelled()
    setup.budget.cancelled = True
    with pytest.raises(RunCancelledError):
        ctx.check_cancelled()


def test_remaining_seconds_counts_down_to_zero() -> None:
    setup = Setup()
    ctx = setup.node()
    assert ctx.remaining_seconds() == 30
    setup.clock.now += 12.5
    assert ctx.remaining_seconds() == 17.5
    setup.clock.now += 100
    assert ctx.remaining_seconds() == 0


def test_tokens_count_for_the_step_and_the_run() -> None:
    setup = Setup()
    first, second = setup.node(), setup.node()
    first.charge_tokens(StepUsage(input_tokens=30, output_tokens=10, cost_cny=0.1, models=("a",)))
    second.charge_tokens(StepUsage(input_tokens=20, models=("b", "a")))
    assert first.charged == StepUsage(
        input_tokens=30, output_tokens=10, cost_cny=0.1, models=("a",)
    )
    assert setup.budget.used.models == ("a", "b")
    assert setup.budget.total_tokens == 60
    with pytest.raises(NodeExecutionError) as error:
        second.charge_tokens(StepUsage(output_tokens=41))
    assert error.value.code == RunErrorCode.TOKEN_LIMIT_EXCEEDED
    assert setup.budget.total_tokens == 101
    assert second.charged.output_tokens == 41


def test_missed_queries_are_kept_for_formal_runs_only() -> None:
    formal = Setup()
    formal.node().report_missed_query(("kb1",), "报销")
    assert formal.budget.missed == [(("kb1",), "报销")]
    debug = Setup(debug=True)
    debug.node().report_missed_query(("kb1",), "报销")
    assert debug.budget.missed == []


# ---------------------------------------------------------------- 事件出口


def test_previews_are_cut() -> None:
    assert preview("字" * (PREVIEW_MAX_CHARS + 5)) == "字" * PREVIEW_MAX_CHARS
    assert preview({"a": 1}) == {"a": 1}
    assert preview(3) == 3
    big = preview(["长" * 100] * 100)
    assert isinstance(big, str)
    assert len(big.encode("utf-8")) <= PREVIEW_MAX_BYTES
    assert preview([object()]) is None


def test_cut_utf8_does_not_split_characters() -> None:
    assert cut_utf8("中文", 4) == "中"
    assert cut_utf8("中文", 6) == "中文"
    assert cut_utf8("abc", 2) == "ab"


def test_outputs_preview_keeps_the_names() -> None:
    assert outputs_preview({"text": "好", "n": 1}) == {"text": "好", "n": 1}
    assert outputs_preview({}) is None
    assert outputs_preview(None) is None


async def test_wrong_event_data_is_a_programming_error() -> None:
    publisher = EventPublisher(RunEventStream(FakeAsyncRedis()), "run")
    with pytest.raises(TypeError):
        await publisher.publish(RunEventName.NODE_START, DeltaData(node_id="n", text="x"))


class BrokenStream:
    async def publish(self, run_id: str, event_type: str, data: dict[str, Any]) -> str:
        raise ConnectionError("redis down")

    async def expire_stream(self, run_id: str, ttl_seconds: int | None = None) -> None:
        raise ConnectionError("redis down")


async def test_publish_failures_are_only_logged(caplog: pytest.LogCaptureFixture) -> None:
    stream: Any = BrokenStream()
    publisher = EventPublisher(stream, "run")
    with caplog.at_level(logging.WARNING, logger="app.runtime.engine"):
        await publisher.publish(RunEventName.DELTA, DeltaData(node_id="n", text="x"))
        await publisher.expire()
    assert len(caplog.records) == 2


async def test_expire_sets_a_ttl_on_the_stream() -> None:
    redis = FakeAsyncRedis()
    publisher = EventPublisher(RunEventStream(redis, default_ttl_seconds=60), "run")
    await publisher.publish(RunEventName.DELTA, DeltaData(node_id="n", text="x"))
    await publisher.expire()
    assert 0 < await redis.ttl(RunEventStream.stream_key("run")) <= 60


# ---------------------------------------------------------------- 步骤的序列化


def test_clip_json_keeps_small_values_and_marks_big_ones() -> None:
    assert isinstance(clip_json(None, 100), Null)
    assert clip_json({"a": "中"}, 100) == {"a": "中"}
    clipped = clip_json({"a": "长" * 100}, 50)
    assert clipped[TRUNCATED_KEY] is True
    assert len(clipped[TRUNCATED_TEXT_KEY].encode("utf-8")) <= 50
    assert is_truncated(clipped)
    assert not is_truncated({"a": 1})
    assert not is_truncated(None)


def test_clip_json_stores_unknown_types_as_text() -> None:
    class Odd:
        def __str__(self) -> str:
            return "odd"

    assert clip_json({"a": Odd()}, 100) == {"a": "odd"}


def test_usage_json_shape() -> None:
    assert isinstance(usage_json(None), Null)
    usage = StepUsage(input_tokens=1, output_tokens=2, cost_cny=0.5, models=("m",))
    assert usage_json(usage) == {
        "input_tokens": 1,
        "output_tokens": 2,
        "cost_cny": 0.5,
        "models": ["m"],
    }


# ---------------------------------------------------------------- 尝试次数与幂等键（M2.4）


def test_retries_keep_the_tool_path_and_add_the_attempt_to_agents() -> None:
    setup = Setup()
    tool = setup.node("tool", attempt=2)
    assert tool.attempt == 2
    first_tool = setup.node("tool")
    assert tool.tool_call("node").node_path == "n1"
    assert tool.tool_call("node").idempotency_key == first_tool.tool_call("node").idempotency_key
    agent = setup.node("agent", attempt=2, node_path="loop/3/n1")
    assert agent.tool_call("c1").node_path == "loop/3/n1@2"
    first = setup.node("agent", node_path="loop/3/n1")
    assert first.tool_call("c1").node_path == "loop/3/n1"
    assert first.tool_call("c1").idempotency_key != agent.tool_call("c1").idempotency_key
