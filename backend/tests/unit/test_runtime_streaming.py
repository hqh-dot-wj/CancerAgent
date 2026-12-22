"""回复节点的流式转发（docs/design/agent-v1.md 第 14.6 节）：分接口、多个回复节点的先后、
提前开始的回复节点从头到尾。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.agent.enums import AgentKind
from app.runtime.engine.context import NodeContext, NodeOutcome, PlannedNode, failed
from app.runtime.engine.execution import ExecutionLimits
from app.runtime.engine.streaming import AnswerSequencer, TextTap
from app.runtime.enums import RunErrorCode, RunStatus
from tests.helpers.runtime_fakes import default_outputs, engine_harness, graph_of, streaming_script

pytestmark = pytest.mark.unit

START = {"id": "start", "type": "start"}


async def _settle(rounds: int = 20) -> None:
    """让别的任务跑几轮；这里的任务之间只有内存里的等待，不需要真的等时间。"""
    for _ in range(rounds):
        await asyncio.sleep(0)


def _answer(node_id: str, text: str) -> dict[str, Any]:
    return {"id": node_id, "type": "answer", "config": {"text": text}}


# ---------------------------------------------------------------- 分接口


async def test_reader_gets_what_was_written_before_it_came() -> None:
    tap = TextTap()
    tap.write("前")
    tap.write("面")
    got: list[str] = []

    async def read() -> None:
        async for chunk in tap.follow():
            got.append(chunk)

    reader = asyncio.create_task(read())
    await _settle()
    assert got == ["前面"]
    tap.write("后")
    await _settle()
    assert got == ["前面", "后"]
    tap.close(ok=True)
    await reader
    assert tap.closed
    assert tap.ok


async def test_closed_tap_ignores_writes_and_keeps_the_first_close() -> None:
    tap = TextTap()
    tap.write("")
    tap.close(ok=False)
    tap.write("迟到")
    tap.close(ok=True)
    assert [chunk async for chunk in tap.follow()] == []
    assert not tap.ok


async def test_every_reader_reads_from_the_start() -> None:
    tap = TextTap()
    tap.write("a")
    tap.write("b")
    tap.close(ok=True)
    first = [chunk async for chunk in tap.follow()]
    second = [chunk async for chunk in tap.follow()]
    assert first == second == ["ab"]


# ---------------------------------------------------------------- 多个回复节点的先后


class Sent:
    def __init__(self, *, slow: bool = False) -> None:
        self.items: list[tuple[str, str]] = []
        self.slow = slow

    async def __call__(self, node_id: str, text: str) -> None:
        if self.slow:
            await asyncio.sleep(0)
        self.items.append((node_id, text))


async def test_later_answers_are_buffered_until_their_turn() -> None:
    sent = Sent()
    sequencer = AnswerSequencer(("a", "b"), sent)
    await sequencer.write("b", "2")
    await sequencer.write("a", "1")
    await sequencer.write("b", "3")
    assert sent.items == [("a", "1")]
    await sequencer.finish("a")
    assert sent.items == [("a", "1"), ("b", "23")]
    await sequencer.write("b", "4")
    await sequencer.finish("b")
    assert sent.items[-1] == ("b", "4")
    assert sequencer.answer() == "1234"
    assert sequencer.text_of("b") == "234"


async def test_finished_later_answer_is_flushed_with_the_earlier_one() -> None:
    sent = Sent()
    sequencer = AnswerSequencer(("a", "b", "c"), sent)
    await sequencer.write("b", "2")
    await sequencer.finish("b")
    await sequencer.write("c", "3")
    assert sent.items == []
    await sequencer.write("a", "1")
    await sequencer.finish("a")
    assert sent.items == [("a", "1"), ("b", "2"), ("c", "3")]


async def test_concurrent_finishes_keep_the_order() -> None:
    sent = Sent(slow=True)
    sequencer = AnswerSequencer(("a", "b", "c"), sent)
    await sequencer.write("b", "2")
    await sequencer.write("c", "3")
    await asyncio.gather(sequencer.finish("c"), sequencer.finish("a"), sequencer.finish("b"))
    assert sent.items == [("b", "2"), ("c", "3")]
    assert sequencer.answer() == "23"


async def test_answer_only_counts_text_that_was_sent() -> None:
    sent = Sent()
    sequencer = AnswerSequencer(("a", "b"), sent)
    await sequencer.write("a", "1")
    await sequencer.write("b", "没轮到")
    assert sequencer.answer() == "1"


# ---------------------------------------------------------------- 提前开始的回复节点


def _stream_graph(text: str) -> Any:
    return graph_of(
        AgentKind.CHAT,
        [START, {"id": "llm", "type": "llm"}, _answer("ans", text)],
        [("start", "llm"), ("llm", "ans")],
    )


async def test_answer_streams_the_source_text_as_it_arrives() -> None:
    release = asyncio.Event()
    graph = _stream_graph("前：{{#llm.text#}}。后{{#sys.user_name#}}")
    harness = engine_harness(
        graph, scripts={"llm": streaming_script(["你", "好"], release=release)}
    )
    running = asyncio.create_task(harness.run())
    await _settle()
    # llm 还没结束：前一段和已经到的增量先推出去了
    assert harness.steps.statuses()["llm"] == "running"
    assert "".join(text for _node, text in await harness.deltas()) == "前：你好"
    release.set()
    result = await running
    assert result.status == RunStatus.SUCCEEDED
    deltas = await harness.deltas()
    assert {node for node, _text in deltas} == {"ans"}
    assert "".join(text for _node, text in deltas) == "前：你好。后测试用户"
    assert result.answer == "前：你好。后测试用户"
    assert harness.steps.of("ans").detail == {"text": "前：你好。后测试用户"}


async def test_source_knows_whether_its_text_is_forwarded() -> None:
    seen: dict[str, bool] = {}

    async def record(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        seen[node.id] = ctx.streams_text()
        return NodeOutcome(status="succeeded", outputs=default_outputs(node))

    # forwarded 的 text 由回复节点直接转发；quiet 的 text 先进模板，没有人转发
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            {"id": "forwarded", "type": "llm"},
            {"id": "quiet", "type": "llm"},
            {"id": "t", "type": "template", "config": {"template": "{{#quiet.text#}}"}},
            _answer("ans", "{{#forwarded.text#}}{{#t.output#}}"),
        ],
        [
            ("start", "forwarded"),
            ("start", "quiet"),
            ("quiet", "t"),
            ("forwarded", "ans"),
            ("t", "ans"),
        ],
    )
    await engine_harness(graph, scripts={"forwarded": record, "quiet": record}).run()
    assert seen == {"forwarded": True, "quiet": False}


async def test_failed_source_cancels_the_answer_and_keeps_its_own_error() -> None:
    async def stream_then_fail(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        ctx.stream_text("半")
        await _settle()
        return failed(RunErrorCode.MODEL_UNAVAILABLE, "断了")

    harness = engine_harness(_stream_graph("答：{{#llm.text#}}"), scripts={"llm": stream_then_fail})
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error_node_id == "llm"
    assert result.error is not None
    assert result.error.code == RunErrorCode.MODEL_UNAVAILABLE
    assert harness.steps.statuses()["ans"] == "cancelled"
    assert result.answer == "答：半"


async def test_two_streaming_answers_keep_their_order() -> None:
    release = asyncio.Event()
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            {"id": "l1", "type": "llm"},
            {"id": "l2", "type": "llm"},
            _answer("a1", "{{#l1.text#}}"),
            _answer("a2", "[{{#l2.text#}}]"),
        ],
        [("start", "l1"), ("start", "l2"), ("l1", "a1"), ("l2", "a2")],
    )
    scripts = {
        "l1": streaming_script(["一", "二"], release=release),
        "l2": streaming_script(["甲", "乙"]),
    }
    harness = engine_harness(graph, scripts=scripts)
    running = asyncio.create_task(harness.run())
    await _settle()
    assert harness.steps.statuses()["a2"] == "succeeded"
    assert {node for node, _text in await harness.deltas()} == {"a1"}
    release.set()
    result = await running
    deltas = await harness.deltas()
    assert deltas[-1] == ("a2", "[甲乙]")
    assert "".join(text for node, text in deltas if node == "a1") == "一二"
    assert result.answer == "一二[甲乙]"


async def test_early_answers_count_toward_the_parallel_limit() -> None:
    release = asyncio.Event()
    limits = ExecutionLimits(
        max_parallel=1, max_node_executions=100, timeout_seconds=30, max_run_tokens=100_000
    )
    harness = engine_harness(
        _stream_graph("答：{{#llm.text#}}"),
        scripts={"llm": streaming_script(["你", "好"], release=release)},
        limits=limits,
    )
    running = asyncio.create_task(harness.run())
    await _settle()
    assert "ans" not in harness.steps.statuses()
    release.set()
    result = await running
    # 等 llm 结束才跑：一次渲染全文
    assert await harness.deltas() == [("ans", "答：你好")]
    assert result.answer == "答：你好"


async def test_answer_that_cannot_start_early_renders_at_the_end() -> None:
    release = asyncio.Event()
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            {"id": "llm", "type": "llm"},
            {"id": "kb", "type": "knowledge_retrieval"},
            _answer("ans", "{{#llm.text#}}"),
        ],
        [("start", "llm"), ("start", "kb"), ("llm", "ans"), ("kb", "ans")],
    )

    async def kb(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        await release.wait()
        return NodeOutcome(status="succeeded", outputs=default_outputs(node))

    harness = engine_harness(graph, scripts={"llm": streaming_script(["你", "好"]), "kb": kb})
    running = asyncio.create_task(harness.run())
    await _settle()
    assert await harness.deltas() == []  # kb 的线还没定，不能提前开始
    release.set()
    result = await running
    assert await harness.deltas() == [("ans", "你好")]
    assert result.answer == "你好"


# ---------------------------------------------------------------- 错误策略看的交出状态（M2.4）


def test_text_counts_as_delivered_once_an_answer_claimed_the_tap() -> None:
    tap = TextTap()
    tap.write("没人读")
    assert (tap.claimed, tap.delivered) == (False, False)
    tap.claim()
    assert (tap.claimed, tap.delivered) == (True, True)
    empty = TextTap()
    empty.claim()
    assert (empty.claimed, empty.delivered) == (True, False)
