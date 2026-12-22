"""引擎里的容器（docs/design/agent-v1.md 第 28.5 节）：每轮一个调度器跑内部计划，不连库。

迭代、循环、聚合用真的执行器（经 ScriptedExecutor 的脚本转过去），调模型的节点用脚本。
一轮的变量池、步骤和事件上的位置、整次运行的计数、幂等键的节点路径、暂停、取消、跳过。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.agent.dsl import Ref
from app.agent.enums import AgentKind
from app.runtime.engine.context import (
    NodeContext,
    NodeError,
    NodeOutcome,
    PlannedNode,
    StepUsage,
    failed,
    tool_call_context,
)
from app.runtime.engine.events import RunEventName
from app.runtime.engine.execution import ExecutionLimits
from app.runtime.enums import RunErrorCode, RunStatus, StepStatus
from app.runtime.nodes.aggregator import AggregatorExecutor
from app.runtime.nodes.iteration import IterationExecutor
from app.runtime.nodes.loop import LoopExecutor
from tests.helpers.runtime_fakes import (
    ENGINE_RUN_ID,
    Script,
    blocking_script,
    confirm_script,
    engine_harness,
    graph_of,
    run_meta,
)

pytestmark = pytest.mark.unit

START_ITEMS = {
    "id": "start",
    "type": "start",
    "config": {"inputs": [{"name": "items", "type": "array[string]"}]},
}
LLM_CONFIG = {"model": {"model_or_route": "route_small"}, "prompt": "{{#iter.item#}}"}


def _real(executor: Any) -> Script:
    """容器、聚合用真的执行器。"""

    async def run(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        return await executor.run(node, ctx)

    return run


CONTAINERS: dict[str, Script] = {
    "iter": _real(IterationExecutor()),
    "loop": _real(LoopExecutor()),
    "agg": _real(AggregatorExecutor()),
}


def _iteration(**config: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "items": {"ref": ["start", "items"]},
        "output": {"ref": ["inner", "output"]},
    }
    values.update(config)
    return {"id": "iter", "type": "iteration", "config": values}


def _inside(node: dict[str, Any], parent: str = "iter") -> dict[str, Any]:
    return {**node, "parent_id": parent}


def _template(node_id: str, text: str) -> dict[str, Any]:
    return {"id": node_id, "type": "template", "config": {"template": text}}


def _llm(node_id: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": node_id, "type": "llm", "config": config or LLM_CONFIG}


def _end(**outputs: tuple[str, str]) -> dict[str, Any]:
    items = [{"name": name, "value": {"ref": list(ref)}} for name, ref in outputs.items()]
    return {"id": "end", "type": "end", "config": {"outputs": items}}


def _iteration_graph(inner: dict[str, Any], **config: Any) -> Any:
    return graph_of(
        AgentKind.TASK,
        [START_ITEMS, _iteration(**config), _inside(inner), _end(result=("iter", "output"))],
        [("start", "iter"), ("iter", "body", "inner"), ("iter", "out", "end")],
    )


def _limits(**overrides: Any) -> ExecutionLimits:
    values: dict[str, Any] = {
        "max_parallel": 4,
        "max_node_executions": 100,
        "timeout_seconds": 30,
        "max_run_tokens": 100_000,
    }
    values.update(overrides)
    return ExecutionLimits(**values)


# ---------------------------------------------------------------- 迭代


async def test_iteration_runs_the_body_once_per_item() -> None:
    graph = _iteration_graph(_template("inner", "答：{{#iter.item#}}"))
    harness = engine_harness(graph, scripts=CONTAINERS, inputs={"items": ["a", "b"]})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"result": ["答：a", "答：b"]}
    container = harness.steps.of("iter")
    assert container.parent_step_id is None
    assert container.output == {"output": ["答：a", "答：b"]}
    inner = [step for step in harness.steps.final() if step.node_id == "inner"]
    assert [(s.parent_step_id, s.iteration_index, s.status) for s in inner] == [
        (container.id, 0, StepStatus.SUCCEEDED),
        (container.id, 1, StepStatus.SUCCEEDED),
    ]
    assert [s.input for s in inner] == [{"iter.item": "a"}, {"iter.item": "b"}]
    for event in (RunEventName.NODE_START, RunEventName.NODE_END):
        placed = [
            (data["parent_step_id"], data["iteration_index"], data["iteration_total"])
            for data in await harness.named(event)
            if data["node_id"] == "inner"
        ]
        assert placed == [(str(container.id), 0, 2), (str(container.id), 1, 2)]
    outer = (await harness.node_ends())["iter"]
    assert (outer["parent_step_id"], outer["iteration_index"]) == (None, None)
    # 内部节点的输出只在那一轮里，不进主图的池；执行次数含每轮的内部节点
    assert "inner" not in result.pool
    assert result.pool["iter"] == {"output": ["答：a", "答：b"]}
    assert result.usage["node_executions"] == 5


async def test_rounds_run_in_parallel_and_collect_in_item_order() -> None:
    gates = {item: asyncio.Event() for item in "abc"}

    async def wait_for_turn(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        item = ctx.resolve(Ref(ref=("iter", "item")))
        if item == "c":
            gates["c"].set()
        await gates[item].wait()
        # c 先结束，然后放 b，再放 a：结束的顺序和项的顺序相反
        if item == "c":
            gates["b"].set()
        if item == "b":
            gates["a"].set()
        return NodeOutcome(status="succeeded", outputs={"text": item.upper()})

    graph = _iteration_graph(_llm("inner"), parallelism=3, output={"ref": ["inner", "text"]})
    scripts = {**CONTAINERS, "inner": wait_for_turn}
    harness = engine_harness(graph, scripts=scripts, inputs={"items": ["a", "b", "c"]})
    result = await harness.run()
    assert result.outputs == {"result": ["A", "B", "C"]}


async def test_a_failed_item_fails_the_iteration_and_cancels_the_rest() -> None:
    started = asyncio.Event()

    async def fail_on_b(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        item = ctx.resolve(Ref(ref=("iter", "item")))
        if item == "a":
            started.set()
            await asyncio.Event().wait()
        await started.wait()
        return failed(RunErrorCode.MODEL_ERROR, "模型出错")

    graph = _iteration_graph(_llm("inner"), parallelism=2, output={"ref": ["inner", "text"]})
    scripts = {**CONTAINERS, "inner": fail_on_b}
    harness = engine_harness(graph, scripts=scripts, inputs={"items": ["a", "b", "c"]})
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error == NodeError(RunErrorCode.MODEL_ERROR, "第 2 项：模型出错")
    assert result.error_node_id == "iter"
    inner = {
        step.iteration_index: step.status
        for step in harness.steps.final()
        if step.node_id == "inner"
    }
    # 第 3 项排在后面，没开始就停了
    assert inner == {0: StepStatus.CANCELLED, 1: StepStatus.FAILED}
    assert harness.steps.of("iter").status == StepStatus.FAILED
    assert harness.steps.of("iter").error_message == "第 2 项：模型出错"


async def test_null_keeps_the_place_of_a_failed_item_and_the_run_goes_on() -> None:
    async def fail_on_b(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        item = ctx.resolve(Ref(ref=("iter", "item")))
        if item == "b":
            return failed(RunErrorCode.MODEL_ERROR, "模型出错")
        return NodeOutcome(status="succeeded", outputs={"text": item})

    graph = _iteration_graph(_llm("inner"), on_item_error="null", output={"ref": ["inner", "text"]})
    scripts = {**CONTAINERS, "inner": fail_on_b}
    harness = engine_harness(graph, scripts=scripts, inputs={"items": ["a", "b", "c"]})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"result": ["a", None, "c"]}
    ends = [
        data for data in await harness.named(RunEventName.NODE_END) if data["node_id"] == "inner"
    ]
    assert [data["status"] for data in ends] == ["succeeded", "failed", "succeeded"]


async def test_container_usage_is_the_sum_of_its_rounds() -> None:
    async def charged(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        usage = StepUsage(input_tokens=5, output_tokens=3, models=("mdl_small",))
        ctx.charge_tokens(usage)
        return NodeOutcome(status="succeeded", outputs={"text": "x"}, usage=usage)

    graph = _iteration_graph(_llm("inner"), output={"ref": ["inner", "text"]})
    scripts = {**CONTAINERS, "inner": charged}
    harness = engine_harness(graph, scripts=scripts, inputs={"items": ["a", "b"]})
    result = await harness.run()
    assert harness.steps.of("iter").usage == StepUsage(10, 6, 0.0, ("mdl_small",))
    # 整次运行的用量按 RunBudget 算，不把容器步骤和内部步骤加在一起
    assert (result.usage["input_tokens"], result.usage["output_tokens"]) == (10, 6)
    end = (await harness.node_ends())["iter"]
    assert end["tokens"] == {"input": 10, "output": 6}


async def test_node_executions_are_counted_across_rounds() -> None:
    graph = _iteration_graph(_template("inner", "{{#iter.item#}}"))
    harness = engine_harness(
        graph,
        scripts=CONTAINERS,
        inputs={"items": ["a", "b", "c"]},
        limits=_limits(max_node_executions=4),
    )
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error == NodeError(
        RunErrorCode.NODE_LIMIT_EXCEEDED, "第 3 项：节点执行次数超过上限 4"
    )
    assert result.usage["node_executions"] == 4


async def test_tool_calls_inside_a_round_use_the_round_path() -> None:
    keys: list[tuple[str, str]] = []

    async def call_tool(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        call = ctx.tool_call("node")
        keys.append((call.node_path, call.idempotency_key))
        return NodeOutcome(status="succeeded", outputs={"text": call.node_path})

    graph = _iteration_graph(_llm("inner"), output={"ref": ["inner", "text"]})
    scripts = {**CONTAINERS, "inner": call_tool}
    harness = engine_harness(graph, scripts=scripts, inputs={"items": ["a", "b"]})
    result = await harness.run()
    assert result.outputs == {"result": ["iter/0/inner", "iter/1/inner"]}
    meta = run_meta(run_id=str(ENGINE_RUN_ID))
    expected = tool_call_context(
        meta, step_id="s", node_path="iter/1/inner", call_id="node", deadline=0
    )
    assert keys[1] == ("iter/1/inner", expected.idempotency_key)


async def test_pausing_inside_a_round_fails_with_pause_unsupported() -> None:
    graph = _iteration_graph(_llm("inner"), output={"ref": ["inner", "text"]})
    scripts = {**CONTAINERS, "inner": confirm_script("send_mail")}
    harness = engine_harness(graph, scripts=scripts, inputs={"items": ["a"]})
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error == NodeError(
        RunErrorCode.PAUSE_UNSUPPORTED, "第 1 项：容器里的节点不能暂停"
    )
    assert result.pause is None
    inner = [step for step in harness.steps.final() if step.node_id == "inner"]
    assert [(s.status, s.error_code) for s in inner] == [(StepStatus.FAILED, "PAUSE_UNSUPPORTED")]


async def test_pausing_inside_a_round_follows_the_error_policy() -> None:
    inner = {
        **_llm("inner"),
        "error_policy": {"on_error": "default", "default_output": {"text": "不用确认"}},
    }
    graph = _iteration_graph(inner, output={"ref": ["inner", "text"]})
    scripts = {**CONTAINERS, "inner": confirm_script("send_mail")}
    harness = engine_harness(graph, scripts=scripts, inputs={"items": ["a", "b"]})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"result": ["不用确认", "不用确认"]}


async def test_an_unreached_container_is_skipped_with_nothing_inside() -> None:
    check = {
        "id": "check",
        "type": "if_else",
        "config": {
            "cases": [
                {
                    "id": "yes",
                    "condition": {"items": [{"left": {"ref": ["start", "items"]}, "op": "empty"}]},
                }
            ]
        },
    }
    graph = graph_of(
        AgentKind.TASK,
        [
            START_ITEMS,
            check,
            _iteration(),
            _inside(_template("inner", "{{#iter.item#}}")),
            _end(result=("iter", "output")),
        ],
        [
            ("start", "check"),
            ("check", "yes", "iter"),
            ("check", "else", "end"),
            ("iter", "body", "inner"),
            ("iter", "out", "end"),
        ],
    )
    harness = engine_harness(graph, scripts=CONTAINERS, inputs={"items": ["a"]})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"result": None}
    assert harness.steps.statuses() == {
        "start": "succeeded",
        "check": "succeeded",
        "iter": "skipped",
        "end": "succeeded",
    }


async def test_cancel_reaches_every_round() -> None:
    started = asyncio.Event()
    graph = _iteration_graph(_llm("inner"), parallelism=2, output={"ref": ["inner", "text"]})
    scripts = {**CONTAINERS, "inner": blocking_script(started)}
    harness = engine_harness(graph, scripts=scripts, inputs={"items": ["a", "b"]})
    task = asyncio.create_task(harness.run())
    await started.wait()
    harness.execution.cancel()
    result = await task
    assert result.status == RunStatus.CANCELLED
    statuses = [(step.node_id, step.status) for step in harness.steps.final()]
    assert statuses == [
        ("start", StepStatus.SUCCEEDED),
        ("iter", StepStatus.CANCELLED),
        ("inner", StepStatus.CANCELLED),
        ("inner", StepStatus.CANCELLED),
    ]


# ---------------------------------------------------------------- 循环、聚合


def _loop_graph(kind: AgentKind = AgentKind.TASK, **config: Any) -> Any:
    values: dict[str, Any] = {
        "max_iterations": 5,
        "variables": [{"name": "count", "type": "number", "initial": {"value": 0}}],
        "updates": [{"variable": "count", "value": {"ref": ["inc", "n"]}}],
        "break_condition": {
            "items": [{"left": {"ref": ["loop", "count"]}, "op": "ge", "right": {"value": 3}}]
        },
    }
    values.update(config)
    inc = _llm(
        "inc",
        {
            "model": {"model_or_route": "route_small"},
            "prompt": "{{#loop.count#}}",
            "response_format": {"kind": "json", "fields": [{"name": "n", "type": "number"}]},
        },
    )
    return graph_of(
        kind,
        [
            {"id": "start", "type": "start"},
            {"id": "loop", "type": "loop", "config": values},
            _inside(inc, "loop"),
            _end(count=("loop", "count"), rounds=("loop", "iterations")),
        ],
        [("start", "loop"), ("loop", "body", "inc"), ("loop", "out", "end")],
    )


async def test_loop_updates_its_variables_until_the_break_condition() -> None:
    seen: list[tuple[Any, ...]] = []

    async def increment(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        count = ctx.resolve(Ref(ref=("loop", "count")))
        index = ctx.resolve(Ref(ref=("loop", "index")))
        # 上一轮自己的输出读不到：内部节点的输出只在那一轮里
        seen.append((index, count, ctx.resolve(Ref(ref=("inc", "n")))))
        return NodeOutcome(status="succeeded", outputs={"text": "", "n": count + 1})

    harness = engine_harness(_loop_graph(), scripts={**CONTAINERS, "inc": increment})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"count": 3, "rounds": 3}
    assert seen == [(0, 0, None), (1, 1, None), (2, 2, None)]
    rounds = [step for step in harness.steps.final() if step.node_id == "inc"]
    assert [(step.iteration_index, step.input) for step in rounds] == [
        (0, {"loop.count": 0}),
        (1, {"loop.count": 1}),
        (2, {"loop.count": 2}),
    ]
    totals = {
        data["iteration_total"]
        for data in await harness.named(RunEventName.NODE_START)
        if data["node_id"] == "inc"
    }
    assert totals == {None}


async def test_a_failed_round_fails_the_loop() -> None:
    script = _real_failure(RunErrorCode.MODEL_ERROR, "模型出错")
    harness = engine_harness(_loop_graph(), scripts={**CONTAINERS, "inc": script})
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error == NodeError(RunErrorCode.MODEL_ERROR, "第 1 轮：模型出错")
    assert result.error_node_id == "loop"


def _real_failure(code: RunErrorCode, message: str) -> Script:
    async def run(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        return failed(code, message)

    return run


async def test_conversation_variables_set_in_a_round_reach_the_main_pool() -> None:
    assign = {
        "id": "assign",
        "type": "variable_assigner",
        "config": {
            "items": [{"variable": "asked", "op": "append", "value": {"ref": ["loop", "index"]}}]
        },
    }
    graph = graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start"},
            {"id": "loop", "type": "loop", "config": {"max_iterations": 3}},
            _inside(assign, "loop"),
            {"id": "ans", "type": "answer", "config": {"text": "{{#conv.asked#}}"}},
        ],
        [("start", "loop"), ("loop", "body", "assign"), ("loop", "out", "ans")],
        conversation=[{"name": "asked", "type": "array[number]"}],
    )
    harness = engine_harness(graph, scripts=CONTAINERS, inputs={"query": "x"})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.conversation == {"asked": [0, 1, 2]}
    assert result.answer == "[0,1,2]"


async def test_aggregator_takes_the_branch_that_ran() -> None:
    check = {
        "id": "check",
        "type": "if_else",
        "config": {
            "cases": [
                {
                    "id": "yes",
                    "condition": {
                        "items": [{"left": {"ref": ["start", "items"]}, "op": "not_empty"}]
                    },
                }
            ]
        },
    }
    refs = [{"ref": ["left", "output"]}, {"ref": ["right", "output"]}]
    aggregator = {
        "id": "agg",
        "type": "aggregator",
        "config": {
            "groups": [
                {"name": "first", "mode": "first", "refs": refs},
                {"name": "all", "mode": "all", "refs": refs},
            ]
        },
    }
    graph = graph_of(
        AgentKind.TASK,
        [
            START_ITEMS,
            check,
            _template("left", "有"),
            _template("right", "无"),
            aggregator,
            _end(first=("agg", "first"), all=("agg", "all")),
        ],
        [
            ("start", "check"),
            ("check", "yes", "left"),
            ("check", "else", "right"),
            ("left", "agg"),
            ("right", "agg"),
            ("agg", "end"),
        ],
    )
    harness = engine_harness(graph, scripts=CONTAINERS, inputs={"items": ["a"]})
    result = await harness.run()
    assert result.outputs == {"first": "有", "all": ["有"]}
    assert harness.steps.statuses()["right"] == "skipped"
