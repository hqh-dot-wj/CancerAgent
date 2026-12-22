"""迭代、循环、聚合的执行器（docs/design/agent-v1.md 第 3.4、28.5 节），用 FakeNodeContext。

每一轮由 FakeNodeContext.body 给出结果；引擎里真跑内部子图的见 test_runtime_engine_containers.py。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.agent.dsl import NodeType
from app.runtime.engine.context import (
    BodyResult,
    BodyRound,
    NodeError,
    NodeOutcome,
    RunCancelledError,
)
from app.runtime.enums import RunErrorCode
from app.runtime.nodes.aggregator import AggregatorExecutor
from app.runtime.nodes.iteration import IterationExecutor
from app.runtime.nodes.loop import LoopExecutor
from tests.helpers.runtime_fakes import FakeNodeContext
from tests.helpers.runtime_harness_fakes import node

pytestmark = pytest.mark.unit

ITEMS = ("start", "items")
OUTPUT = ("inner", "text")
FAILED = NodeError(RunErrorCode.TOOL_FAILED, "工具出错")


def _ref(key: tuple[str, str]) -> dict[str, Any]:
    return {"ref": list(key)}


async def _iterate(ctx: FakeNodeContext, **config: Any) -> NodeOutcome:
    values: dict[str, Any] = {"items": _ref(ITEMS), "output": _ref(OUTPUT)}
    values.update(config)
    return await IterationExecutor().run(node(NodeType.ITERATION, values, node_id="iter"), ctx)


def _echo(prefix: str = "") -> Any:
    """每轮把 item 加上前缀当作内部节点的输出。"""

    async def body(round_: BodyRound) -> BodyResult:
        return BodyResult("succeeded", {OUTPUT: f"{prefix}{round_.values['item']}"})

    return body


def _failing(failed_items: set[str], error: NodeError = FAILED) -> Any:
    async def body(round_: BodyRound) -> BodyResult:
        item = round_.values["item"]
        if item in failed_items:
            return BodyResult("failed", {OUTPUT: None}, error)
        return BodyResult("succeeded", {OUTPUT: item.upper()})

    return body


# ---------------------------------------------------------------- 迭代


async def test_each_item_runs_one_round_in_order() -> None:
    ctx = FakeNodeContext(body=_echo("答：")).set(*ITEMS, ["a", "b", "c"])
    outcome = await _iterate(ctx)
    assert outcome.status == "succeeded"
    assert outcome.outputs == {"output": ["答：a", "答：b", "答：c"]}
    assert outcome.handles == ("out",)
    assert [(r.index, dict(r.values), r.collect, r.total) for r in ctx.rounds] == [
        (0, {"item": "a", "index": 0}, (OUTPUT,), 3),
        (1, {"item": "b", "index": 1}, (OUTPUT,), 3),
        (2, {"item": "c", "index": 2}, (OUTPUT,), 3),
    ]


async def test_null_items_are_an_empty_list() -> None:
    ctx = FakeNodeContext(body=_echo()).set(*ITEMS, None)
    outcome = await _iterate(ctx)
    assert outcome.outputs == {"output": []}
    assert ctx.rounds == []
    unset = await _iterate(FakeNodeContext(body=_echo()), items=None)
    assert unset.outputs == {"output": []}


async def test_items_must_be_an_array_of_at_most_100() -> None:
    ctx = FakeNodeContext(body=_echo()).set(*ITEMS, "不是数组")
    outcome = await _iterate(ctx)
    assert outcome.error is not None
    assert outcome.error.code == RunErrorCode.OUTPUT_INVALID
    ctx = FakeNodeContext(body=_echo()).set(*ITEMS, [str(i) for i in range(101)])
    outcome = await _iterate(ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code == RunErrorCode.ITERATION_TOO_MANY_ITEMS
    assert "101" in outcome.error.message
    assert ctx.rounds == []


async def test_without_output_each_item_is_null() -> None:
    ctx = FakeNodeContext(body=_echo()).set(*ITEMS, ["a", "b"])
    outcome = await _iterate(ctx, output=None)
    assert outcome.outputs == {"output": [None, None]}
    assert ctx.rounds[0].collect == ()


async def test_parallel_rounds_are_collected_in_item_order() -> None:
    running: list[int] = []
    peak = 0

    async def body(round_: BodyRound) -> BodyResult:
        nonlocal peak
        running.append(round_.index)
        peak = max(peak, len(running))
        # 排在后面的先跑完
        for _ in range(10 - round_.index):
            await asyncio.sleep(0)
        running.remove(round_.index)
        return BodyResult("succeeded", {OUTPUT: round_.index})

    ctx = FakeNodeContext(body=body).set(*ITEMS, list("abcdefg"))
    outcome = await _iterate(ctx, parallelism=3)
    assert outcome.outputs == {"output": [0, 1, 2, 3, 4, 5, 6]}
    assert peak == 3


async def test_terminate_cancels_the_other_rounds() -> None:
    cancelled: list[int] = []

    async def body(round_: BodyRound) -> BodyResult:
        if round_.index == 1:
            return BodyResult("failed", {}, FAILED)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(round_.index)
            raise
        raise AssertionError("不会走到这里")

    ctx = FakeNodeContext(body=body).set(*ITEMS, ["a", "b", "c", "d"])
    outcome = await _iterate(ctx, parallelism=3)
    assert outcome.status == "failed"
    assert outcome.error == NodeError(RunErrorCode.TOOL_FAILED, "第 2 项：工具出错")
    assert sorted(cancelled) == [0, 2]
    # 失败以后不再开新的一轮
    assert [r.index for r in ctx.rounds] == [0, 1, 2]


async def test_skip_drops_failed_items_and_null_keeps_their_place() -> None:
    ctx = FakeNodeContext(body=_failing({"b"})).set(*ITEMS, ["a", "b", "c"])
    skipped = await _iterate(ctx, on_item_error="skip")
    assert skipped.outputs == {"output": ["A", "C"]}
    ctx = FakeNodeContext(body=_failing({"b"})).set(*ITEMS, ["a", "b", "c"])
    nulled = await _iterate(ctx, on_item_error="null")
    assert nulled.outputs == {"output": ["A", None, "C"]}


async def test_run_level_errors_fail_whatever_on_item_error_says() -> None:
    limit = NodeError(RunErrorCode.NODE_LIMIT_EXCEEDED, "节点执行次数超过上限 100")
    ctx = FakeNodeContext(body=_failing({"b"}, limit)).set(*ITEMS, ["a", "b", "c"])
    outcome = await _iterate(ctx, on_item_error="skip")
    assert outcome.error == NodeError(
        RunErrorCode.NODE_LIMIT_EXCEEDED, "第 2 项：节点执行次数超过上限 100"
    )


async def test_cancel_reaches_the_iteration() -> None:
    async def body(round_: BodyRound) -> BodyResult:
        raise RunCancelledError

    ctx = FakeNodeContext(body=body).set(*ITEMS, ["a", "b"])
    with pytest.raises(RunCancelledError):
        await _iterate(ctx, parallelism=2)
    ctx = FakeNodeContext(body=_echo(), cancelled=True).set(*ITEMS, ["a"])
    with pytest.raises(RunCancelledError):
        await _iterate(ctx)
    assert ctx.rounds == []


# ---------------------------------------------------------------- 循环

COUNT_INC = ("inc", "n")


def _loop_config(**config: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "max_iterations": 5,
        "variables": [
            {"name": "count", "type": "number", "initial": {"value": 0}},
            {"name": "last", "type": "number"},
        ],
        "updates": [
            {"variable": "count", "value": _ref(COUNT_INC)},
            {"variable": "last", "value": _ref(("loop", "count"))},
        ],
    }
    values.update(config)
    return values


def _counting(round_: BodyRound) -> Any:
    """内部节点把 count 加 1。"""
    return {COUNT_INC: round_.values["count"] + 1}


async def _loop(ctx: FakeNodeContext, **config: Any) -> NodeOutcome:
    planned_node = node(NodeType.LOOP, _loop_config(**config), node_id="loop")
    return await LoopExecutor().run(planned_node, ctx)


def _body(make_values: Any) -> Any:
    async def body(round_: BodyRound) -> BodyResult:
        return BodyResult("succeeded", make_values(round_))

    return body


async def test_loop_runs_to_max_iterations_without_a_break_condition() -> None:
    ctx = FakeNodeContext(body=_body(_counting))
    outcome = await _loop(ctx, max_iterations=3)
    assert outcome.status == "succeeded"
    # 后面的更新看得到前面刚更新的值
    assert outcome.outputs == {"count": 3, "last": 3, "iterations": 3}
    assert [dict(r.values) for r in ctx.rounds] == [
        {"index": 0, "count": 0, "last": None},
        {"index": 1, "count": 1, "last": 1},
        {"index": 2, "count": 2, "last": 2},
    ]
    assert all(r.total is None for r in ctx.rounds)
    assert ctx.rounds[0].collect == (COUNT_INC, ("loop", "count"))


async def test_break_condition_sees_the_updated_variables() -> None:
    condition = {"items": [{"left": _ref(("loop", "count")), "op": "ge", "right": {"value": 2}}]}
    ctx = FakeNodeContext(body=_body(_counting))
    outcome = await _loop(ctx, break_condition=condition)
    assert outcome.outputs == {"count": 2, "last": 2, "iterations": 2}
    # 更新和结束条件里同一个引用只取一次
    assert ctx.rounds[0].collect == (COUNT_INC, ("loop", "count"))


async def test_break_condition_can_read_inner_outputs_index_and_outside_values() -> None:
    condition = {
        "logic": "or",
        "items": [
            {"left": _ref(("inner", "done")), "op": "is_true"},
            {"left": _ref(("loop", "index")), "op": "ge", "right": _ref(("start", "limit"))},
        ],
    }
    ctx = FakeNodeContext(body=_body(lambda r: {("inner", "done"): None, COUNT_INC: 1}))
    ctx.set("start", "limit", 1)
    outcome = await _loop(ctx, break_condition=condition, updates=[])
    # 第 2 轮（index 1）跑完时 index >= limit
    assert outcome.outputs == {"count": 0, "last": None, "iterations": 2}
    done = FakeNodeContext(body=_body(lambda r: {("inner", "done"): True, COUNT_INC: 1}))
    done.set("start", "limit", 9)
    outcome = await _loop(done, break_condition=condition, updates=[])
    assert outcome.outputs == {"count": 0, "last": None, "iterations": 1}


async def test_initial_values_are_constants_refs_or_null() -> None:
    variables = [
        {"name": "a", "type": "string", "initial": {"value": "常量"}},
        {"name": "b", "type": "string", "initial": _ref(("start", "topic"))},
        {"name": "c", "type": "string"},
        {"name": "", "type": "string", "initial": {"value": "名字空着的不算"}},
    ]
    ctx = FakeNodeContext(body=_body(lambda r: {})).set("start", "topic", "报销")
    outcome = await _loop(ctx, variables=variables, updates=[], max_iterations=1)
    assert outcome.outputs == {"a": "常量", "b": "报销", "c": None, "iterations": 1}


async def test_a_failed_round_fails_the_loop() -> None:
    async def body(round_: BodyRound) -> BodyResult:
        if round_.index == 1:
            return BodyResult("failed", {}, FAILED)
        return BodyResult("succeeded", _counting(round_))

    ctx = FakeNodeContext(body=body)
    outcome = await _loop(ctx)
    assert outcome.error == NodeError(RunErrorCode.TOOL_FAILED, "第 2 轮：工具出错")
    assert len(ctx.rounds) == 2


async def test_cancel_stops_the_loop_between_rounds() -> None:
    ctx = FakeNodeContext(body=_body(_counting), cancelled=True)
    with pytest.raises(RunCancelledError):
        await _loop(ctx)
    assert ctx.rounds == []


# ---------------------------------------------------------------- 聚合


async def _aggregate(ctx: FakeNodeContext, groups: list[dict[str, Any]]) -> NodeOutcome:
    planned_node = node(NodeType.AGGREGATOR, {"groups": groups}, node_id="agg")
    return await AggregatorExecutor().run(planned_node, ctx)


async def test_first_takes_the_first_value_and_all_keeps_the_present_ones() -> None:
    refs = [_ref(("a", "text")), _ref(("b", "text")), _ref(("c", "text"))]
    ctx = FakeNodeContext().set("a", "text", None).set("b", "text", "乙").set("c", "text", "丙")
    outcome = await _aggregate(
        ctx,
        [
            {"name": "first", "mode": "first", "refs": refs},
            {"name": "all", "mode": "all", "refs": refs},
            {"name": "", "mode": "all", "refs": refs},
        ],
    )
    assert outcome.status == "succeeded"
    assert outcome.outputs == {"first": "乙", "all": ["乙", "丙"]}


async def test_nothing_reached_is_null_or_an_empty_list() -> None:
    refs = [_ref(("a", "text")), _ref(("b", "text"))]
    ctx = FakeNodeContext().set("a", "text", None).set("b", "text", None)
    groups = [
        {"name": "first", "mode": "first", "refs": refs},
        {"name": "all", "mode": "all", "refs": refs},
    ]
    outcome = await _aggregate(ctx, groups)
    assert outcome.outputs == {"first": None, "all": []}
