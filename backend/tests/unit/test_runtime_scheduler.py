"""调度与执行（docs/design/agent-v1.md 第 14.2–14.6、14.8、14.10 节），不连库，用假的执行器。

跳过传播、汇合、并行、回复顺序、各项上限、失败与取消、步骤和事件。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from app.agent.enums import AgentKind
from app.runtime.engine.context import (
    NodeContext,
    NodeError,
    NodeExecutionError,
    NodeOutcome,
    PlannedNode,
    StepUsage,
    failed,
)
from app.runtime.engine.execution import ExecutionLimits
from app.runtime.engine.node_context import TRUNCATED_WARNING
from app.runtime.engine.render import RENDER_MAX_CHARS
from app.runtime.engine.scheduler import INTERNAL_MESSAGE
from app.runtime.enums import RunErrorCode, RunStatus, StepStatus
from tests.helpers.runtime_fakes import (
    Script,
    blocking_script,
    default_outputs,
    engine_harness,
    graph_of,
    outcome_script,
)

pytestmark = pytest.mark.unit

START = {"id": "start", "type": "start"}
LLM = {"type": "llm"}


def _llm(node_id: str) -> dict[str, Any]:
    return {"id": node_id, **LLM}


def _answer(node_id: str, text: str) -> dict[str, Any]:
    return {"id": node_id, "type": "answer", "config": {"text": text}}


def _template(node_id: str, text: str) -> dict[str, Any]:
    return {"id": node_id, "type": "template", "config": {"template": text}}


def _if_query(node_id: str, op: str, right: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"left": {"ref": ["start", "query"]}, "op": op}
    if right is not None:
        item["right"] = {"value": right}
    return {
        "id": node_id,
        "type": "if_else",
        "config": {"cases": [{"id": "yes", "condition": {"items": [item]}}]},
    }


def _limits(**overrides: Any) -> ExecutionLimits:
    values: dict[str, Any] = {
        "max_parallel": 4,
        "max_node_executions": 100,
        "timeout_seconds": 30,
        "max_run_tokens": 100_000,
    }
    values.update(overrides)
    return ExecutionLimits(**values)


# ---------------------------------------------------------------- 正常跑完


async def test_chat_run_renders_the_answer() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _template("t", "问：{{#start.query#}}"), _answer("ans", "{{#t.output#}}。")],
        [("start", "t"), ("t", "ans")],
    )
    harness = engine_harness(graph, inputs={"query": "报销"})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.answer == "问：报销。"
    assert result.outputs is None
    assert result.error is None
    assert await harness.deltas() == [("ans", "问：报销。")]
    assert harness.steps.statuses() == {"start": "succeeded", "t": "succeeded", "ans": "succeeded"}
    assert result.usage["node_executions"] == 3
    assert result.pool["t"] == {"output": "问：报销"}


async def test_events_for_each_node_come_in_order() -> None:
    graph = graph_of(AgentKind.CHAT, [START, _answer("ans", "好")], [("start", "ans")])
    harness = engine_harness(graph)
    await harness.run()
    names = [(name, data.get("node_id")) for name, data in await harness.events()]
    assert names == [
        ("node.start", "start"),
        ("node.end", "start"),
        ("node.start", "ans"),
        ("delta", "ans"),
        ("node.end", "ans"),
    ]
    end = (await harness.node_ends())["ans"]
    assert end["status"] == "succeeded"
    assert end["step_id"] == str(harness.steps.of("ans").id)


async def test_task_run_returns_the_end_outputs() -> None:
    graph = graph_of(
        AgentKind.TASK,
        [
            {
                "id": "start",
                "type": "start",
                "config": {"inputs": [{"name": "topic", "type": "string", "required": True}]},
            },
            _template("t", "关于{{#start.topic#}}"),
            {
                "id": "end",
                "type": "end",
                "config": {
                    "outputs": [
                        {"name": "summary", "value": {"ref": ["t", "output"]}},
                        {"name": "topic", "value": {"ref": ["start", "topic"]}},
                    ]
                },
            },
        ],
        [("start", "t"), ("t", "end")],
    )
    result = await engine_harness(graph, inputs={"topic": "报销"}).run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"summary": "关于报销", "topic": "报销"}
    assert result.answer is None


async def test_task_that_never_reaches_the_end_fails() -> None:
    graph = graph_of(
        AgentKind.TASK,
        [
            START,
            _if_query("check", "eq", "走"),
            _template("t", "x"),
            {"id": "end", "type": "end", "config": {"outputs": []}},
        ],
        [("start", "check"), ("check", "yes", "t"), ("t", "end")],
    )
    harness = engine_harness(graph, inputs={"query": "不走"})
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error is not None
    assert result.error.code == RunErrorCode.END_NOT_REACHED
    assert result.outputs is None
    assert harness.steps.statuses()["end"] == "skipped"


# ---------------------------------------------------------------- 分支、跳过、汇合


def _branch_graph() -> Any:
    return graph_of(
        AgentKind.CHAT,
        [
            START,
            _if_query("check", "eq", "甲"),
            _llm("a"),
            _llm("b"),
            _template("join", "{{#a.text#}}|{{#b.text#}}"),
            _answer("ans", "{{#join.output#}}"),
        ],
        [
            ("start", "check"),
            ("check", "yes", "a"),
            ("check", "else", "b"),
            ("a", "join"),
            ("b", "join"),
            ("join", "ans"),
        ],
    )


async def test_unchosen_branch_is_skipped_and_the_join_runs_once() -> None:
    harness = engine_harness(_branch_graph(), inputs={"query": "甲"})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert harness.executor.calls == ["a"]
    assert harness.steps.statuses() == {
        "start": "succeeded",
        "check": "succeeded",
        "a": "succeeded",
        "b": "skipped",
        "join": "succeeded",
        "ans": "succeeded",
    }
    # 被跳过的节点输出全是 null，渲染成空串
    assert result.answer == "a.text|"
    assert result.pool["b"] == {"text": None}
    assert harness.steps.of("check").detail == {"case": "yes"}


async def test_skipped_nodes_only_get_node_end() -> None:
    harness = engine_harness(_branch_graph(), inputs={"query": "乙"})
    await harness.run()
    events = await harness.events()
    assert ("node.start", "a") not in [(name, data.get("node_id")) for name, data in events]
    skipped = [data for name, data in events if name == "node.end" and data["node_id"] == "a"]
    assert len(skipped) == 1
    assert skipped[0]["status"] == "skipped"
    step = harness.steps.of("a")
    assert step.status == StepStatus.SKIPPED
    assert step.started_at == step.ended_at


async def test_skipping_propagates_through_a_chain() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _if_query("check", "eq", "甲"), _llm("a"), _llm("a2"), _answer("ans", "完")],
        [
            ("start", "check"),
            ("check", "yes", "a"),
            ("a", "a2"),
            ("a2", "ans"),
            ("check", "else", "ans"),
        ],
    )
    harness = engine_harness(graph, inputs={"query": "乙"})
    result = await harness.run()
    assert result.answer == "完"
    assert harness.executor.calls == []
    assert harness.steps.statuses()["a2"] == "skipped"


async def test_node_with_every_input_skipped_is_skipped() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _if_query("check", "eq", "甲"), _llm("a"), _llm("b"), _answer("ans", "完")],
        [
            ("start", "check"),
            ("check", "yes", "a"),
            ("check", "yes", "b"),
            ("a", "ans"),
            ("b", "ans"),
        ],
    )
    harness = engine_harness(graph, inputs={"query": "乙"})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.answer == ""
    assert harness.steps.statuses()["ans"] == "skipped"


# ---------------------------------------------------------------- 并行与顺序


class Tracker:
    """记下同时在跑的节点数的峰值。"""

    def __init__(self) -> None:
        self.active = 0
        self.peak = 0

    def script(self) -> Script:
        async def run(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.01)
            self.active -= 1
            return NodeOutcome(status="succeeded", outputs=default_outputs(node))

        return run


def _fan_out(count: int) -> Any:
    ids = [f"m{index}" for index in range(count)]
    return ids, graph_of(
        AgentKind.CHAT,
        [START, *[_llm(node_id) for node_id in ids], _answer("ans", "完")],
        [*[("start", node_id) for node_id in ids], *[(node_id, "ans") for node_id in ids]],
    )


@pytest.mark.parametrize(("max_parallel", "peak"), [(1, 1), (2, 2), (4, 3)])
async def test_ready_nodes_run_in_parallel_up_to_the_limit(max_parallel: int, peak: int) -> None:
    ids, graph = _fan_out(3)
    tracker = Tracker()
    scripts = {node_id: tracker.script() for node_id in ids}
    harness = engine_harness(graph, scripts=scripts, limits=_limits(max_parallel=max_parallel))
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert tracker.peak == peak
    assert harness.steps.statuses()["ans"] == "succeeded"


async def test_ready_queue_runs_by_layer_then_node_id() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _llm("c"), _llm("b"), _llm("a"), _llm("deep")],
        [("start", "c"), ("start", "b"), ("b", "deep"), ("start", "a")],
    )
    harness = engine_harness(graph, limits=_limits(max_parallel=1))
    await harness.run()
    assert harness.executor.calls == ["a", "b", "c", "deep"]


async def test_later_answers_wait_for_earlier_ones() -> None:
    # first（第 2 层）等慢的 llm；second（第 3 层）先跑完，但要排在 first 后面推送
    release = asyncio.Event()

    async def slow(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        await release.wait()
        return NodeOutcome(status="succeeded", outputs=default_outputs(node))

    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            _llm("llm"),
            _answer("first", "一"),
            _template("t1", "x"),
            _template("t2", "y"),
            _answer("second", "二"),
        ],
        [("start", "llm"), ("llm", "first"), ("start", "t1"), ("t1", "t2"), ("t2", "second")],
    )
    harness = engine_harness(graph, scripts={"llm": slow})
    running = asyncio.create_task(harness.run())
    for _ in range(50):
        await asyncio.sleep(0)
    assert harness.steps.statuses().get("second") == "succeeded"
    assert await harness.deltas() == []
    release.set()
    result = await running
    assert await harness.deltas() == [("first", "一"), ("second", "二")]
    assert result.answer == "一二"


async def test_skipped_answer_lets_the_next_one_through() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            _if_query("check", "eq", "甲"),
            _answer("first", "一"),
            _template("t", "x"),
            _template("t2", "y"),
            _answer("second", "二"),
        ],
        [
            ("start", "check"),
            ("check", "yes", "first"),
            ("start", "t"),
            ("t", "t2"),
            ("t2", "second"),
        ],
    )
    harness = engine_harness(graph, inputs={"query": "乙"})
    result = await harness.run()
    assert result.answer == "二"
    assert await harness.deltas() == [("second", "二")]


# ---------------------------------------------------------------- 失败


async def test_failed_node_stops_the_run_and_cancels_the_others() -> None:
    started = asyncio.Event()

    async def fail_after_start(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        await started.wait()
        return failed(RunErrorCode.MODEL_UNAVAILABLE, "模型不可用")

    graph = graph_of(
        AgentKind.CHAT,
        [START, _llm("bad"), _llm("slow"), _llm("after"), _answer("ans", "完")],
        [("start", "bad"), ("start", "slow"), ("bad", "after"), ("slow", "ans"), ("after", "ans")],
    )
    harness = engine_harness(
        graph, scripts={"bad": fail_after_start, "slow": blocking_script(started)}
    )
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error == NodeError(RunErrorCode.MODEL_UNAVAILABLE, "模型不可用")
    assert result.error_node_id == "bad"
    assert harness.executor.calls == ["bad", "slow"]
    statuses = harness.steps.statuses()
    assert statuses["bad"] == "failed"
    assert statuses["slow"] == "cancelled"
    assert "after" not in statuses
    bad = harness.steps.of("bad")
    assert (bad.error_code, bad.error_message) == ("MODEL_UNAVAILABLE", "模型不可用")
    ends = await harness.node_ends()
    assert ends["bad"]["error"] == {"code": "MODEL_UNAVAILABLE", "message": "模型不可用"}
    assert "slow" not in ends  # 被取消的步骤不发 node.end


async def test_unhandled_exception_is_an_internal_error(caplog: pytest.LogCaptureFixture) -> None:
    async def boom(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        raise RuntimeError("连接串 secret=abc")

    graph = graph_of(AgentKind.CHAT, [START, _llm("llm")], [("start", "llm")])
    harness = engine_harness(graph, scripts={"llm": boom})
    with caplog.at_level(logging.ERROR, logger="app.runtime.engine"):
        result = await harness.run()
    assert result.error == NodeError(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE)
    step = harness.steps.of("llm")
    assert step.error_message == INTERNAL_MESSAGE
    assert "secret" not in str(await harness.events())
    assert any(record.exc_info and "secret" in str(record.exc_info[1]) for record in caplog.records)


async def test_node_execution_error_keeps_its_code() -> None:
    async def raise_error(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        raise NodeExecutionError(RunErrorCode.RETRIEVAL_FAILED, "检索失败")

    graph = graph_of(AgentKind.CHAT, [START, _llm("llm")], [("start", "llm")])
    result = await engine_harness(graph, scripts={"llm": raise_error}).run()
    assert result.error == NodeError(RunErrorCode.RETRIEVAL_FAILED, "检索失败")


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        (NodeOutcome(status="succeeded", outputs={"text": 1}), RunErrorCode.OUTPUT_INVALID),
        (NodeOutcome(status="succeeded", outputs={"extra": "x"}), RunErrorCode.OUTPUT_INVALID),
        (NodeOutcome(status="succeeded", handles=("nowhere",)), RunErrorCode.INTERNAL_ERROR),
        (NodeOutcome(status="paused"), RunErrorCode.INTERNAL_ERROR),
        (NodeOutcome(status="failed"), RunErrorCode.INTERNAL_ERROR),
    ],
)
async def test_bad_outcomes_fail_the_node(outcome: NodeOutcome, code: RunErrorCode) -> None:
    graph = graph_of(AgentKind.CHAT, [START, _llm("llm")], [("start", "llm")])
    harness = engine_harness(graph, scripts={"llm": outcome_script(outcome)})
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error is not None
    assert result.error.code == code
    assert harness.steps.of("llm").status == StepStatus.FAILED
    assert "llm" not in result.pool


# ---------------------------------------------------------------- 上限


async def test_node_execution_limit() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _llm("a"), _llm("b")],
        [("start", "a"), ("a", "b")],
    )
    harness = engine_harness(graph, limits=_limits(max_node_executions=2))
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error is not None
    assert result.error.code == RunErrorCode.NODE_LIMIT_EXCEEDED
    assert result.error_node_id == "b"
    assert harness.executor.calls == ["a"]
    assert result.usage["node_executions"] == 2


async def test_run_timeout_cancels_the_running_node() -> None:
    graph = graph_of(AgentKind.CHAT, [START, _llm("llm")], [("start", "llm")])
    harness = engine_harness(
        graph, scripts={"llm": blocking_script()}, limits=_limits(timeout_seconds=0.05)
    )
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error is not None
    assert result.error.code == RunErrorCode.RUN_TIMEOUT
    assert result.error_node_id == "llm"
    assert harness.steps.of("llm").status == StepStatus.CANCELLED


async def test_token_limit_fails_the_node_that_goes_over() -> None:
    async def spend(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        ctx.charge_tokens(StepUsage(input_tokens=60, output_tokens=0, models=("m1",)))
        return NodeOutcome(status="succeeded", outputs=default_outputs(node))

    graph = graph_of(AgentKind.CHAT, [START, _llm("a"), _llm("b")], [("start", "a"), ("a", "b")])
    harness = engine_harness(
        graph, scripts={"a": spend, "b": spend}, limits=_limits(max_run_tokens=100)
    )
    result = await harness.run()
    assert result.error is not None
    assert result.error.code == RunErrorCode.TOKEN_LIMIT_EXCEEDED
    assert result.error_node_id == "b"
    assert result.usage["input_tokens"] == 120
    assert harness.steps.of("b").usage == StepUsage(input_tokens=60, models=("m1",))


async def test_usage_adds_up_what_the_nodes_charged() -> None:
    async def spend(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        ctx.charge_tokens(StepUsage(input_tokens=10, output_tokens=5, cost_cny=0.25))
        ctx.charge_tokens(StepUsage(input_tokens=1, output_tokens=1, cost_cny=0.25))
        return NodeOutcome(status="succeeded", outputs=default_outputs(node))

    async def reported(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        ctx.charge_tokens(StepUsage(input_tokens=3))
        usage = StepUsage(input_tokens=3, models=("m2",))
        return NodeOutcome(status="succeeded", outputs=default_outputs(node), usage=usage)

    graph = graph_of(
        AgentKind.CHAT, [START, _llm("a"), _llm("b")], [("start", "a"), ("start", "b")]
    )
    harness = engine_harness(graph, scripts={"a": spend, "b": reported})
    result = await harness.run()
    usage = result.usage
    assert (usage["input_tokens"], usage["output_tokens"], usage["cost_cny"]) == (14, 6, 0.5)
    assert usage["node_executions"] == 3
    assert usage["active_ms"] >= 0
    # 步骤的用量：执行器给了用它，没给用这一步经 ctx 计入的
    assert harness.steps.of("a").usage == StepUsage(input_tokens=11, output_tokens=6, cost_cny=0.5)
    assert harness.steps.of("b").usage == StepUsage(input_tokens=3, models=("m2",))
    ends = await harness.node_ends()
    assert ends["a"]["tokens"] == {"input": 11, "output": 6}


# ---------------------------------------------------------------- 取消与中断


async def test_cancel_stops_the_run() -> None:
    started = asyncio.Event()
    graph = graph_of(
        AgentKind.CHAT,
        [START, _answer("hello", "你好"), _llm("llm"), _answer("ans", "{{#llm.text#}}")],
        [("start", "hello"), ("start", "llm"), ("llm", "ans")],
    )
    harness = engine_harness(graph, scripts={"llm": blocking_script(started)})
    running = asyncio.create_task(harness.run())
    await started.wait()
    harness.execution.cancel()
    result = await running
    assert result.status == RunStatus.CANCELLED
    assert result.error is None
    assert result.answer == "你好"
    statuses = harness.steps.statuses()
    assert statuses["llm"] == "cancelled"
    assert statuses["ans"] == "cancelled"  # 提前开始转发 llm 的回复节点一起取消
    assert harness.steps.of("llm").ended_at is not None


async def test_cancel_is_seen_by_check_cancelled() -> None:
    started = asyncio.Event()

    async def polling(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        started.set()
        while True:
            ctx.check_cancelled()
            await asyncio.sleep(0)

    graph = graph_of(AgentKind.CHAT, [START, _llm("llm")], [("start", "llm")])
    harness = engine_harness(graph, scripts={"llm": polling})
    running = asyncio.create_task(harness.run())
    await started.wait()
    harness.execution.cancel()
    result = await running
    assert result.status == RunStatus.CANCELLED
    assert harness.steps.of("llm").status == StepStatus.CANCELLED


async def test_cancel_before_running_runs_nothing() -> None:
    graph = graph_of(AgentKind.CHAT, [START, _llm("llm")], [("start", "llm")])
    harness = engine_harness(graph)
    harness.execution.cancel()
    result = await harness.run()
    assert result.status == RunStatus.CANCELLED
    assert harness.steps.final() == []


async def test_interrupt_fails_the_run() -> None:
    started = asyncio.Event()
    graph = graph_of(AgentKind.CHAT, [START, _llm("llm")], [("start", "llm")])
    harness = engine_harness(graph, scripts={"llm": blocking_script(started)})
    running = asyncio.create_task(harness.run())
    await started.wait()
    harness.execution.interrupt(NodeError(RunErrorCode.INTERRUPTED, "心跳丢失"))
    result = await running
    assert result.status == RunStatus.FAILED
    assert result.error == NodeError(RunErrorCode.INTERRUPTED, "心跳丢失")


# ---------------------------------------------------------------- 会话变量、步骤记录


def _conversation_graph(*extra: dict[str, Any]) -> Any:
    nodes = [
        START,
        {
            "id": "assign",
            "type": "variable_assigner",
            "config": {
                "items": [
                    {"variable": "topic", "op": "set", "value": {"ref": ["start", "query"]}},
                    {"variable": "asked", "op": "append", "value": {"ref": ["start", "query"]}},
                ]
            },
        },
        _answer("ans", "{{#conv.topic#}}/{{#conv.asked#}}"),
        *extra,
    ]
    edges: list[Any] = [("start", "assign"), ("assign", "ans")]
    edges += [("ans", node["id"]) for node in extra]
    return graph_of(
        AgentKind.CHAT,
        nodes,
        edges,
        conversation=[
            {"name": "topic", "type": "string", "default": {"value": "无"}},
            {"name": "asked", "type": "array[string]"},
        ],
    )


async def test_conversation_variables_are_written_back_on_success() -> None:
    harness = engine_harness(
        _conversation_graph(), inputs={"query": "报销"}, conversation={"asked": ["请假"]}
    )
    result = await harness.run()
    assert result.answer == '报销/["请假","报销"]'
    assert result.conversation == {"topic": "报销", "asked": ["请假", "报销"]}


async def test_conversation_variables_are_dropped_when_the_run_fails() -> None:
    harness = engine_harness(
        _conversation_graph(_llm("bad")),
        scripts={"bad": outcome_script(failed(RunErrorCode.MODEL_UNAVAILABLE, "x"))},
        inputs={"query": "报销"},
    )
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.conversation is None
    assert result.answer == '报销/["报销"]'  # 推送出去的部分照样留下


async def test_steps_record_inputs_outputs_and_render_warnings() -> None:
    long_query = "长" * (RENDER_MAX_CHARS + 1)
    graph = graph_of(
        AgentKind.CHAT,
        [START, _template("t", "{{#start.query#}}"), _answer("ans", "{{#sys.user_name#}}")],
        [("start", "t"), ("t", "ans")],
    )
    harness = engine_harness(graph, inputs={"query": long_query})
    await harness.run()
    step = harness.steps.of("t")
    assert step.input == {"start.query": long_query}
    assert step.output == {"output": long_query[:RENDER_MAX_CHARS]}
    assert step.detail == {"warnings": [TRUNCATED_WARNING]}
    assert step.started_at <= step.ended_at
    answer = harness.steps.of("ans")
    assert answer.input == {"sys.user_name": "测试用户"}
    assert answer.detail == {"text": "测试用户"}
    first = harness.steps.puts[0]
    assert (first.node_id, first.status, first.ended_at) == ("start", StepStatus.RUNNING, None)


async def test_start_node_outputs_its_inputs() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [
            {
                "id": "start",
                "type": "start",
                "config": {
                    "inputs": [
                        {"name": "level", "type": "number", "default": {"value": 2}},
                        {"name": "tags", "type": "array[string]"},
                    ]
                },
            },
        ],
        [],
    )
    harness = engine_harness(graph, inputs={"query": "问", "tags": ["a"]})
    result = await harness.run()
    assert result.pool["start"] == {"query": "问", "files": [], "level": 2, "tags": ["a"]}
    assert harness.steps.of("start").output == result.pool["start"]
