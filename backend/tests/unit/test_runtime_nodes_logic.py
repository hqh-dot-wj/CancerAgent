"""纯逻辑节点的执行器（docs/design/agent-v1.md 第 3.2、14.6、16 节）：开始、条件分支、模板、
变量赋值、回复、结束。用 FakeNodeContext，不经过引擎。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from app.agent.enums import AgentKind
from app.runtime.engine.context import NodeExecutionError, PlannedNode, RunCancelledError
from app.runtime.engine.events import DeltaData, RunEventName
from app.runtime.engine.streaming import AnswerStream, TextTap
from app.runtime.enums import RunErrorCode
from app.runtime.nodes.answer import AnswerExecutor
from app.runtime.nodes.end import EndExecutor
from app.runtime.nodes.if_else import IfElseExecutor
from app.runtime.nodes.start import StartExecutor
from app.runtime.nodes.template import TemplateExecutor
from app.runtime.nodes.variable_assigner import VariableAssignerExecutor
from tests.helpers.runtime_fakes import FakeNodeContext, graph_of, planned

pytestmark = pytest.mark.unit


def _node(config: dict[str, Any], kind: AgentKind = AgentKind.CHAT) -> PlannedNode:
    graph = graph_of(kind, [config], [])
    return planned(graph.nodes[0], kind)


# ---------------------------------------------------------------- 开始


async def test_start_outputs_the_inputs_in_the_pool() -> None:
    node = _node(
        {
            "id": "start",
            "type": "start",
            "config": {"inputs": [{"name": "level", "type": "number"}]},
        }
    )
    ctx = (
        FakeNodeContext()
        .set("start", "query", "问")
        .set("start", "files", [])
        .set("start", "level", 3)
    )
    outcome = await StartExecutor().run(node, ctx)
    assert outcome.status == "succeeded"
    assert dict(outcome.outputs) == {"query": "问", "files": [], "level": 3}
    assert outcome.handles == ("out",)


async def test_task_start_only_has_the_declared_inputs() -> None:
    node = _node(
        {"id": "start", "type": "start", "config": {"inputs": [{"name": "topic"}]}},
        AgentKind.TASK,
    )
    outcome = await StartExecutor().run(node, FakeNodeContext().set("start", "topic", "报销"))
    assert dict(outcome.outputs) == {"topic": "报销"}


# ---------------------------------------------------------------- 条件分支


def _if_else(*cases: tuple[str, str, list[dict[str, Any]]]) -> PlannedNode:
    return _node(
        {
            "id": "check",
            "type": "if_else",
            "config": {
                "cases": [
                    {"id": case_id, "condition": {"logic": logic, "items": items}}
                    for case_id, logic, items in cases
                ]
            },
        }
    )


def _query(op: str, value: Any = None) -> dict[str, Any]:
    item: dict[str, Any] = {"left": {"ref": ["start", "query"]}, "op": op}
    if value is not None:
        item["right"] = {"value": value}
    return item


@pytest.mark.parametrize(
    ("query", "handle"),
    [("报销流程", "money"), ("请假", "leave"), ("报销请假", "money"), ("其他", "else")],
)
async def test_first_true_case_wins(query: str, handle: str) -> None:
    node = _if_else(
        ("money", "and", [_query("contains", "报销")]),
        ("leave", "or", [_query("contains", "请假"), _query("eq", "休假")]),
    )
    outcome = await IfElseExecutor().run(node, FakeNodeContext().set("start", "query", query))
    assert outcome.status == "succeeded"
    assert outcome.handles == (handle,)
    assert outcome.detail == {"case": handle}
    assert dict(outcome.outputs) == {}


async def test_skipped_variable_takes_the_empty_branch() -> None:
    node = _if_else(("blank", "and", [_query("empty")]))
    outcome = await IfElseExecutor().run(node, FakeNodeContext().set("start", "query", None))
    assert outcome.handles == ("blank",)


# ---------------------------------------------------------------- 模板


async def test_template_renders_into_output() -> None:
    node = _node(
        {
            "id": "t",
            "type": "template",
            "config": {"template": "{{#sys.user_name#}}：{{#llm.tags#}}"},
        }
    )
    ctx = FakeNodeContext().set("sys", "user_name", "张三").set("llm", "tags", ["a", "b"])
    outcome = await TemplateExecutor().run(node, ctx)
    assert dict(outcome.outputs) == {"output": '张三：["a","b"]'}


# ---------------------------------------------------------------- 变量赋值


def _assigner(*items: dict[str, Any]) -> PlannedNode:
    return _node({"id": "assign", "type": "variable_assigner", "config": {"items": list(items)}})


async def test_set_writes_constants_and_references() -> None:
    node = _assigner(
        {"variable": "topic", "op": "set", "value": {"ref": ["start", "query"]}},
        {"variable": "count", "op": "set", "value": {"value": 2}},
        {"variable": "note", "op": "set"},
    )
    ctx = FakeNodeContext().set("start", "query", "报销")
    for name in ("topic", "count", "note"):
        ctx.set("conv", name, "旧")
    outcome = await VariableAssignerExecutor().run(node, ctx)
    assert outcome.status == "succeeded"
    assert ctx.conversation == {"topic": "报销", "count": 2, "note": None}
    assert outcome.detail == {
        "assigned": [
            {"variable": "topic", "op": "set", "value": "报销"},
            {"variable": "count", "op": "set", "value": 2},
            {"variable": "note", "op": "set", "value": None},
        ]
    }


async def test_append_adds_one_element() -> None:
    node = _assigner(
        {"variable": "asked", "op": "append", "value": {"ref": ["start", "query"]}},
        {"variable": "asked", "op": "append", "value": {"value": "再问"}},
        {"variable": "fresh", "op": "append", "value": {"value": 1}},
        {"variable": "kept", "op": "append", "value": {"ref": ["skipped", "text"]}},
    )
    ctx = (
        FakeNodeContext()
        .set("start", "query", "报销")
        .set("skipped", "text", None)
        .set("conv", "asked", ["请假"])
        .set("conv", "fresh", None)
        .set("conv", "kept", ["x"])
    )
    outcome = await VariableAssignerExecutor().run(node, ctx)
    assert outcome.status == "succeeded"
    assert ctx.conversation == {"asked": ["请假", "报销", "再问"], "fresh": [1], "kept": ["x"]}


@pytest.mark.parametrize(
    ("current", "cleared"),
    [(["a"], []), ("文本", ""), ({"k": 1}, {}), (3, None), (True, None), (None, None)],
)
async def test_clear_empties_the_value(current: Any, cleared: Any) -> None:
    node = _assigner({"variable": "v", "op": "clear"})
    ctx = FakeNodeContext().set("conv", "v", current)
    await VariableAssignerExecutor().run(node, ctx)
    assert ctx.conversation == {"v": cleared}


async def test_append_to_a_non_array_fails_and_keeps_what_was_assigned() -> None:
    node = _assigner(
        {"variable": "topic", "op": "set", "value": {"value": "新"}},
        {"variable": "topic", "op": "append", "value": {"value": "x"}},
    )
    ctx = FakeNodeContext().set("conv", "topic", "旧")
    outcome = await VariableAssignerExecutor().run(node, ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code == RunErrorCode.OUTPUT_INVALID
    assert outcome.detail == {"assigned": [{"variable": "topic", "op": "set", "value": "新"}]}


@dataclass
class StrictContext(FakeNodeContext):
    """会话变量按类型检查的上下文，像引擎的 assign_conversation 一样报错。"""

    def assign_conversation(self, name: str, value: Any) -> None:
        if not isinstance(value, str):
            raise NodeExecutionError(
                RunErrorCode.OUTPUT_INVALID, f"会话变量 {name} 的类型应为 string"
            )
        super().assign_conversation(name, value)


async def test_type_mismatch_from_the_context_fails_the_node() -> None:
    node = _assigner({"variable": "topic", "op": "set", "value": {"value": 3}})
    outcome = await VariableAssignerExecutor().run(node, StrictContext().set("conv", "topic", ""))
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code == RunErrorCode.OUTPUT_INVALID


async def test_items_without_a_variable_are_ignored() -> None:
    node = _assigner({"op": "set", "value": {"value": 1}})
    ctx = FakeNodeContext()
    outcome = await VariableAssignerExecutor().run(node, ctx)
    assert outcome.status == "succeeded"
    assert ctx.conversation == {}


# ---------------------------------------------------------------- 回复


def _answer(text: str) -> PlannedNode:
    return _node({"id": "ans", "type": "answer", "config": {"text": text}})


async def test_answer_renders_and_emits_one_delta() -> None:
    ctx = FakeNodeContext().set("llm", "text", "好的")
    outcome = await AnswerExecutor().run(_answer("答：{{#llm.text#}}"), ctx)
    assert outcome.status == "succeeded"
    assert outcome.detail == {"text": "答：好的"}
    assert ctx.events == [(RunEventName.DELTA, DeltaData(node_id="ans", text="答：好的"))]


async def test_empty_answer_emits_nothing() -> None:
    ctx = FakeNodeContext().set("llm", "text", None)
    outcome = await AnswerExecutor().run(_answer("{{#llm.text#}}"), ctx)
    assert outcome.detail == {"text": ""}
    assert ctx.events == []


@dataclass
class StreamingContext(FakeNodeContext):
    """引擎给提前开始的回复节点的上下文：多一个 answer_stream()。"""

    stream: AnswerStream | None = None

    def answer_stream(self) -> AnswerStream | None:
        return self.stream


def _texts(ctx: FakeNodeContext) -> list[str]:
    return [data.text for data in ctx.emitted(RunEventName.DELTA) if isinstance(data, DeltaData)]


async def test_streaming_answer_forwards_the_source_text() -> None:
    tap = TextTap()
    stream = AnswerStream("llm", "前{{#sys.user_name#}}：", "。{{#llm.text#}}", tap)
    ctx = StreamingContext(stream=stream).set("sys", "user_name", "张三")
    running = asyncio.create_task(AnswerExecutor().run(_answer("不用这个"), ctx))
    tap.write("你")
    await asyncio.sleep(0)
    tap.write("好")
    ctx.set("llm", "text", "你好")  # 引擎在关上分接口之前把输出写进变量池
    tap.close(ok=True)
    outcome = await running
    assert "".join(_texts(ctx)) == "前张三：你好。你好"
    assert outcome.detail == {"text": "前张三：你好。你好"}


async def test_streaming_answer_stops_when_the_source_does_not_finish() -> None:
    tap = TextTap()
    tap.write("半")
    tap.close(ok=False)
    ctx = StreamingContext(stream=AnswerStream("llm", "", "后", tap))
    with pytest.raises(RunCancelledError):
        await AnswerExecutor().run(_answer("x"), ctx)
    assert _texts(ctx) == ["半"]


async def test_streaming_answer_checks_for_cancellation() -> None:
    tap = TextTap()
    tap.write("一段")
    ctx = StreamingContext(stream=AnswerStream("llm", "", "", tap), cancelled=True)
    with pytest.raises(RunCancelledError):
        await AnswerExecutor().run(_answer("x"), ctx)


async def test_plain_context_renders_the_whole_template() -> None:
    ctx = StreamingContext().set("llm", "text", "全文")
    outcome = await AnswerExecutor().run(_answer("{{#llm.text#}}"), ctx)
    assert outcome.detail == {"text": "全文"}


# ---------------------------------------------------------------- 结束


async def test_end_collects_the_outputs() -> None:
    node = _node(
        {
            "id": "end",
            "type": "end",
            "config": {
                "outputs": [
                    {"name": "summary", "value": {"ref": ["t", "output"]}},
                    {"name": "tags", "value": {"ref": ["llm", "tags"]}},
                    {"name": "", "value": {"ref": ["t", "output"]}},
                    {"name": "unset"},
                ]
            },
        },
        AgentKind.TASK,
    )
    ctx = FakeNodeContext().set("t", "output", "摘要").set("llm", "tags", None)
    outcome = await EndExecutor().run(node, ctx)
    assert outcome.status == "succeeded"
    assert dict(outcome.outputs) == {"summary": "摘要", "tags": None}
    assert outcome.handles == ()
