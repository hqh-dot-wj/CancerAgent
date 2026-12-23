"""引擎的 NodeContext、事件出口、步骤的序列化（docs/design/agent-v1.md 第 11.4、14.4、14.5 节）。"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Sequence
from typing import Any

import pytest
from sqlalchemy.sql.elements import Null

from app.agent.dsl import ConstValue, NodeType, Ref, VarType
from app.agent.enums import AgentKind
from app.core.redis import RunEventStream
from app.runtime.engine.context import (
    FileValue,
    HistoryTurn,
    InputFile,
    NodeExecutionError,
    PlannedNode,
    RunCancelledError,
    RunMeta,
    StepUsage,
)
from app.runtime.engine.events import (
    PREVIEW_MAX_BYTES,
    PREVIEW_MAX_CHARS,
    DeltaData,
    NodeStartData,
    RunEventName,
    ToolCallData,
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
    clip_detail,
    clip_json,
    is_truncated,
    usage_json,
)
from app.runtime.engine.streaming import AnswerSequencer, AnswerStream, TextTap
from app.runtime.enums import RunErrorCode
from app.toolhub.service import SkillOutputFile
from tests.conftest import FakeAsyncRedis
from tests.helpers.runtime_fakes import (
    FAKE_NOW,
    UnusedModelHub,
    UnusedRetrieval,
    graph_of,
    planned,
    run_meta,
)
from tests.helpers.toolhub_fakes import UnusedToolhub, output_file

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


def _nested(levels: int) -> list[Any]:
    value: list[Any] = []
    for _ in range(levels):
        value = [value]
    return value


async def test_previews_never_stop_a_run() -> None:
    """内容来自模型和工具：存不下的字符换掉，套得太深的给文本，转不成 JSON 的不给。"""
    assert preview("a\x00\ud83d") == "a\ufffd\ufffd"
    assert preview({"k\x00": ["\ud83d"], "n": 1}) == {"k\ufffd": ["\ufffd"], "n": 1}
    deep = preview({"a": _nested(200)})
    assert isinstance(deep, str)
    assert json.loads(deep) == {"a": _nested(200)}
    assert preview(_nested(100_000)) is None
    stream = RunEventStream(FakeAsyncRedis())
    call = ToolCallData(node_id="n", call_id="c", arguments_preview=deep)
    await EventPublisher(stream, "run").publish(RunEventName.TOOL_CALL, call)
    (event,) = await stream.read("run")
    assert event.data["arguments_preview"] == deep


def test_cut_utf8_does_not_split_characters() -> None:
    assert cut_utf8("中文", 4) == "中"
    assert cut_utf8("中文", 6) == "中文"
    assert cut_utf8("abc", 2) == "ab"
    # 换成的 U+FFFD 占 3 个字节，也算在里面
    assert cut_utf8("\x00\ud83d", 5) == "\ufffd"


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


def test_clip_json_replaces_what_the_database_cannot_store() -> None:
    assert clip_json({"a\x00": ["\ud83d"]}, 100) == {"a\ufffd": ["\ufffd"]}
    clipped = clip_json({"a": "\ud83d" * 100}, 50)
    assert clipped[TRUNCATED_TEXT_KEY].startswith('{"a":"\ufffd')


def test_clip_json_stores_unknown_types_as_text() -> None:
    class Odd:
        def __str__(self) -> str:
            return "odd"

    assert clip_json({"a": Odd()}, 100) == {"a": "odd"}


def _verbose_detail(calls: int) -> dict[str, Any]:
    """每次调用都有一段 4000 字的输出。"""
    skill = {"exit_code": 3, "stdout": "a" * 4000, "stdout_truncated": False, "stderr": ""}
    items = [{"call_id": f"c{index}", "error": None, "skill": skill} for index in range(calls)]
    return {"harness": "agent-loop/2", "tool_calls": items}


@pytest.mark.parametrize(("calls", "kept"), [(2, 4000), (8, 750), (20, 375), (50, 93)])
def test_clip_detail_shortens_long_texts_before_giving_up(calls: int, kept: int) -> None:
    """放得下的原样存；放不下时一次次减半，截到放得下为止，每次调用都还在。"""
    detail = _verbose_detail(calls)
    clipped = clip_detail(detail, 12_000)
    assert clipped["harness"] == "agent-loop/2"
    assert [call["call_id"] for call in clipped["tool_calls"]] == [f"c{n}" for n in range(calls)]
    cut = kept < 4000
    text = "a" * kept + ("…" if cut else "")
    shown = {"exit_code": 3, "stdout": text, "stdout_truncated": cut, "stderr": ""}
    assert all(call["skill"] == shown for call in clipped["tool_calls"])
    assert detail == _verbose_detail(calls)


def test_clip_detail_marks_the_lists_it_shortened() -> None:
    skill = {"args": ["a" * 4000, "b"], "args_truncated": False, "files": ["x"]}
    clipped = clip_detail({"skill": skill}, 3000)
    args = ["a" * 1500 + "…", "b"]
    assert clipped["skill"] == {"args": args, "args_truncated": True, "files": ["x"]}


def test_clip_detail_keeps_as_much_of_a_single_text_as_fits() -> None:
    """回复节点的详情只有一段全文。"""
    clipped = clip_detail({"text": "字" * 30_000}, 65_536)
    assert clipped == {"text": "字" * 16_384 + "…"}


def test_clip_detail_falls_back_to_the_marker() -> None:
    assert isinstance(clip_detail(None, 100), Null)
    clipped = clip_detail(_verbose_detail(500), 12_000)
    assert is_truncated(clipped)
    assert len(clipped[TRUNCATED_TEXT_KEY].encode("utf-8")) <= 12_000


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


@pytest.mark.parametrize("node_type", ["agent", "skill"])
def test_retries_keep_the_tool_path_and_add_the_attempt_to_agents(node_type: str) -> None:
    """技能节点也由模型决定调什么，和智能体节点一样；技能会话每次尝试换一个。"""
    setup = Setup()
    tool = setup.node("tool", attempt=2)
    assert tool.attempt == 2
    first_tool = setup.node("tool")
    assert tool.tool_call("node").node_path == "n1"
    assert tool.tool_call("node").idempotency_key == first_tool.tool_call("node").idempotency_key
    agent = setup.node(node_type, attempt=2, node_path="loop/3/n1")
    assert agent.tool_call("c1").node_path == "loop/3/n1@2"
    first = setup.node(node_type, node_path="loop/3/n1")
    assert first.tool_call("c1").node_path == "loop/3/n1"
    assert first.tool_call("c1").idempotency_key != agent.tool_call("c1").idempotency_key
    sessions = [ctx.tool_call("c1").session_key for ctx in (first, agent)]
    assert sessions == ["step_1-1", "step_1-2"]


# ---------------------------------------------------------------- 技能的产出文件


class RecordingFiles:
    """RunFiles 的替身：记下收到的运行、步骤和文件。"""

    def __init__(self) -> None:
        self.saved: list[tuple[RunMeta, str, tuple[SkillOutputFile, ...]]] = []
        self.loaded: list[tuple[RunMeta, tuple[Any, ...]]] = []

    async def save(
        self, meta: RunMeta, step_id: str, files: Sequence[SkillOutputFile]
    ) -> tuple[FileValue, ...]:
        self.saved.append((meta, step_id, tuple(files)))
        return ({"id": "rf_1"},)

    async def load(self, meta: RunMeta, values: Sequence[Any]) -> tuple[InputFile, ...]:
        self.loaded.append((meta, tuple(values)))
        return ()


async def test_files_are_kept_for_the_run_and_the_step() -> None:
    setup, files = Setup(), RecordingFiles()
    setup.scope = dataclasses.replace(setup.scope, files=files)
    ctx = setup.node("skill")
    assert await ctx.save_output_files([output_file()]) == ({"id": "rf_1"},)
    assert await ctx.load_input_files([{"id": "rf_2"}]) == ()
    meta = setup.scope.meta
    assert files.saved == [(meta, "step_1", (output_file(),))]
    assert files.loaded == [(meta, ({"id": "rf_2"},))]


async def test_runs_without_a_file_store_cannot_keep_files() -> None:
    """没装配文件存取的运行调到就是引擎的错，不能悄悄当成没有文件。"""
    ctx = Setup().node("skill")
    for work in (ctx.save_output_files([]), ctx.load_input_files([])):
        with pytest.raises(NodeExecutionError) as error:
            await work
        assert error.value.code is RunErrorCode.INTERNAL_ERROR
