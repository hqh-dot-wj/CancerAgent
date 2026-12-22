"""暂停与恢复（docs/design/agent-v1.md 第 5.3、14.7 节），不连库。

用 runtime_fakes 的 pause_harness 分段跑：暂停时按 launcher 的写法存现场、按顺序发待处理项，
处理待处理项走 runtime/pending.py 的写法，恢复像恢复认领那样读回现场。

- 暂停：步骤停在 paused（不写结束时间），用量、详情写进步骤；现场存进 state.paused，
  待处理项存进 state.pending，事件在这一段的最后按顺序发；
- 恢复：同一个步骤、同一个 step_id 再发 node.start，用量和详情整个覆盖，处理结果按暂停时的顺序
  交回执行器；整次运行的用量不重复计；
- 并行分支：一条停下，另一条跑完，后面就绪的节点留到恢复后再启动；
- 恢复后可以再次暂停；超时的确认按拒绝交回；人工输入节点按按钮或 timeout 走出口；
- 暂停的时间不计入运行超时；暂停期间运行结束（取消、失败），停下的步骤一并结束；
- 跟着来源流式转发的回复节点随来源停下，恢复后接着转发，不重复推送；
- 单节点试跑、从这里往下跑也能暂停和恢复；
- 真的工具节点（R4c）：等确认时详情是 pending，批准后才调用，拒绝时节点失败。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from app.agent.dsl import Graph, NodeType
from app.agent.enums import AgentKind
from app.runtime.engine.context import NodeContext, NodeOutcome, PlannedNode, StepUsage
from app.runtime.engine.events import HumanInputItem, RunEventName, ToolConfirmationItem
from app.runtime.engine.modes import plan_of, start_point
from app.runtime.engine.progress import GraphProgress, Resume, ResumePoint
from app.runtime.engine.runs import ClaimedRun
from app.runtime.engine.steps import StepRecord
from app.runtime.enums import DebugMode, RunErrorCode, RunStatus, StepStatus
from tests.helpers.runtime_fakes import (
    ENGINE_RUN_ID,
    ENGINE_SYS,
    FAKE_NOW,
    PauseClock,
    PauseHarness,
    RecordingSteps,
    blocking_script,
    confirm_script,
    decided_script,
    default_outputs,
    graph_of,
    pause_harness,
    repause_script,
)
from tests.helpers.runtime_tool_fakes import recorded
from tests.helpers.toolhub_fakes import FakeToolhub, operation, tool_result

pytestmark = pytest.mark.unit

START = {"id": "start", "type": "start"}
TOPIC_START = {
    "id": "start",
    "type": "start",
    "config": {"inputs": [{"name": "topic", "type": "string", "required": True}]},
}
WAIT_SECONDS = 2.0


def _end(**outputs: tuple[str, str]) -> dict[str, Any]:
    items = [{"name": name, "value": {"ref": list(ref)}} for name, ref in outputs.items()]
    return {"id": "end", "type": "end", "config": {"outputs": items}}


def _template(node_id: str, text: str) -> dict[str, Any]:
    return {"id": node_id, "type": "template", "config": {"template": text}}


def _ask_graph() -> Graph:
    return graph_of(
        AgentKind.TASK,
        [START, {"id": "ask", "type": "llm"}, _end(summary=("ask", "text"))],
        [("start", "ask"), ("ask", "end")],
    )


def _parallel_graph() -> Graph:
    """a 会停下；b 跑得慢，c 跟在 b 后面。"""
    return graph_of(
        AgentKind.TASK,
        [
            START,
            {"id": "a", "type": "llm"},
            {"id": "b", "type": "llm"},
            _template("c", "{{#b.text#}}"),
            _end(a=("a", "text"), c=("c", "output")),
        ],
        [("start", "a"), ("start", "b"), ("b", "c"), ("a", "end"), ("c", "end")],
    )


def _review_graph() -> Graph:
    """人工输入：通过走 ok，驳回走 no，超时走 late。"""
    review = {
        "id": "hi",
        "type": "human_input",
        "config": {
            "title": "审批",
            "content": "请审批：{{#start.topic#}}",
            "fields": [
                {
                    "name": "comment",
                    "type": "string",
                    "label": "意见",
                    "default": {"value": "同意"},
                },
                {"name": "score", "type": "number", "label": "评分", "required": True},
            ],
            "actions": [
                {"id": "approve", "label": "通过", "style": "primary"},
                {"id": "reject", "label": "驳回", "style": "danger"},
            ],
            "timeout_minutes": 60,
        },
    }
    return graph_of(
        AgentKind.TASK,
        [
            TOPIC_START,
            review,
            _template("ok", "通过：{{#hi.comment#}}/{{#hi.score#}}"),
            _template("no", "驳回"),
            _template("late", "超时：{{#hi.action#}}/{{#hi.comment#}}"),
            _end(ok=("ok", "output"), late=("late", "output")),
        ],
        [
            ("start", "hi"),
            ("hi", "approve", "ok"),
            ("hi", "reject", "no"),
            ("hi", "timeout", "late"),
            ("ok", "end"),
            ("no", "end"),
            ("late", "end"),
        ],
    )


def _confirmations(h: PauseHarness) -> list[ToolConfirmationItem]:
    items = h.pending()
    assert all(isinstance(item, ToolConfirmationItem) for item in items)
    return [item for item in items if isinstance(item, ToolConfirmationItem)]


class _WatchedSteps(RecordingSteps):
    """某个节点的步骤写成某个状态时设上 seen。"""

    def __init__(self, node_id: str, status: StepStatus) -> None:
        super().__init__()
        self._target = (node_id, status)
        self.seen = asyncio.Event()

    def put(self, record: StepRecord) -> None:
        super().put(record)
        if (record.node_id, record.status) == self._target:
            self.seen.set()


def _watch(h: PauseHarness, node_id: str, status: StepStatus) -> asyncio.Event:
    """开始之前换上：harness 每一段开始时才把步骤记录交给引擎。"""
    watched = _WatchedSteps(node_id, status)
    h.steps = watched
    return watched.seen


def _charge(usage: StepUsage) -> Callable[[NodeContext], None]:
    def charge(ctx: NodeContext) -> None:
        ctx.charge_tokens(usage)

    return charge


# ---------------------------------------------------------------- 暂停


async def test_pause_keeps_the_step_open_and_stores_the_scene() -> None:
    detail = {"tool_calls": [{"id": "call_1", "status": "pending"}]}
    usage = StepUsage(10, 5, 0.01, ("qwen-max",))
    h = pause_harness(
        _ask_graph(),
        scripts={"ask": confirm_script("create", "update", usage=usage, detail=detail)},
    )
    result = await h.start()

    assert result.status == RunStatus.PAUSED
    assert result.pause is not None
    create, update = _confirmations(h)
    assert [create.tool.operation, update.tool.operation] == ["create", "update"]
    step = h.steps.of("ask")
    assert (step.status, step.ended_at) == (StepStatus.PAUSED, None)
    # 暂停时步骤就记下这次的用量和 pending 状态的工具调用（详情）
    assert step.usage == usage
    assert step.detail == detail
    assert {create.step_id, update.step_id} == {str(step.id)}
    assert create.deadline_at == FAKE_NOW + timedelta(minutes=30)
    assert result.pause.deadline == create.deadline_at

    paused = h.state["paused"]
    (held,) = paused["nodes"]
    assert (held["node_id"], held["step_id"]) == ("ask", str(step.id))
    assert held["items"] == [create.item_id, update.item_id]
    assert held["resume_data"] == {"operations": ["create", "update"]}
    assert held["usage"] == {
        "input_tokens": 10,
        "output_tokens": 5,
        "cost_cny": 0.01,
        "models": ["qwen-max"],
    }
    assert (paused["ready"], paused["remaining_ms"]) == ([], 30_000)
    assert h.state["resolutions"] == {}
    assert h.usage["node_executions"] == 2

    # 待处理项事件在这一段的最后、按顺序连着发
    events = await h.events()
    assert [name for name, _data in events] == [
        "node.start",
        "node.end",
        "node.start",
        "node.end",
        "tool.confirm_required",
        "tool.confirm_required",
    ]
    end = events[3][1]
    assert (end["node_id"], end["status"]) == ("ask", "paused")
    assert end["tokens"] == {"input": 10, "output": 5}
    assert [data["item_id"] for _name, data in events[4:]] == [create.item_id, update.item_id]
    assert events[4][1]["tool"]["tool_name"] == "CRM"


async def test_resume_reopens_the_step_and_overwrites_usage_and_detail() -> None:
    h = pause_harness(
        _ask_graph(),
        scripts={
            "ask": confirm_script(
                "create",
                "update",
                usage=StepUsage(10, 5),
                detail={"tool_calls": ["pending"]},
                before=_charge(StepUsage(10, 5)),
            )
        },
        resumes={
            "ask": decided_script(
                usage=StepUsage(30, 12),
                detail={"tool_calls": ["done"]},
                before=_charge(StepUsage(20, 7)),
            )
        },
    )
    await h.start()
    first = h.steps.of("ask")
    create, update = _confirmations(h)

    # 逐项处理：先处理后一项，还剩一项时不恢复
    assert [item.item_id for item in h.decide((update.item_id, False))] == [create.item_id]
    assert [item["item_id"] for item in h.state["pending"]] == [create.item_id]
    assert set(h.state["resolutions"]) == {update.item_id}
    assert h.decide((create.item_id, True)) == []
    result = await h.resume()

    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"summary": "approved,rejected"}
    ((node_id, resumed),) = h.executor.resumed
    assert node_id == "ask"
    assert resumed.data == {"operations": ["create", "update"]}
    # 处理结果按暂停时的顺序交回，和处理的先后无关
    assert [item.item_id for item in resumed.resolutions] == [create.item_id, update.item_id]
    step = h.steps.of("ask")
    assert (step.id, step.started_at) == (first.id, first.started_at)
    assert step.status == StepStatus.SUCCEEDED
    assert step.ended_at is not None
    # 恢复后的用量是这个步骤的合计，覆盖暂停时记的；详情整个换成新的
    assert step.usage == StepUsage(30, 12)
    assert step.detail == {"tool_calls": ["done"]}
    # 整次运行的用量只按 charge_tokens 计：暂停前 10 + 5，恢复后 20 + 7
    assert (result.usage["input_tokens"], result.usage["output_tokens"]) == (30, 12)
    assert result.usage["node_executions"] == 3

    events = await h.events()
    names = [name for name, _data in events]
    # 恢复后的第一条事件：同一个 step_id 再发一次 node.start
    resumed_event = events[names.index("tool.confirm_required") + 2]
    assert resumed_event[0] == "node.start"
    assert (resumed_event[1]["node_id"], resumed_event[1]["step_id"]) == ("ask", str(first.id))
    ask_ends = [data for name, data in events if name == "node.end" and data["node_id"] == "ask"]
    assert [data["status"] for data in ask_ends] == ["paused", "succeeded"]
    assert ask_ends[-1]["tokens"] == {"input": 30, "output": 12}


async def test_parallel_branch_finishes_while_the_other_waits() -> None:
    release = asyncio.Event()

    async def slow(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        await release.wait()
        return NodeOutcome(status="succeeded", outputs=default_outputs(node))

    h = pause_harness(
        _parallel_graph(),
        scripts={"a": confirm_script("create"), "b": slow},
        resumes={"a": decided_script()},
    )
    paused = _watch(h, "a", StepStatus.PAUSED)
    running = asyncio.create_task(h.start())
    await asyncio.wait_for(paused.wait(), WAIT_SECONDS)
    # a 停下以后还在等正在跑的 b，不发待处理项
    assert not running.done()
    assert "tool.confirm_required" not in await h.names()
    release.set()
    result = await running

    assert result.status == RunStatus.PAUSED
    assert h.steps.statuses() == {"start": "succeeded", "a": "paused", "b": "succeeded"}
    # b 跑完后 c 就绪了，但有节点停下以后不再启动新节点：留到恢复后
    assert h.state["paused"]["ready"] == ["c"]
    assert (await h.names())[-1] == "tool.confirm_required"

    (item,) = h.pending()
    h.decide((item.item_id, True))
    result = await h.resume()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"a": "approved", "c": "b.text"}
    assert set(h.steps.statuses().values()) == {"succeeded"}
    assert result.usage["node_executions"] == 5


async def test_resumed_node_can_pause_again() -> None:
    h = pause_harness(
        _ask_graph(),
        scripts={"ask": confirm_script("create")},
        resumes={"ask": repause_script("delete")},
    )
    await h.start()
    step_id = str(h.steps.of("ask").id)
    (first,) = h.pending()
    h.decide((first.item_id, True))

    result = await h.resume()
    assert result.status == RunStatus.PAUSED
    (second,) = _confirmations(h)
    assert second.item_id != first.item_id
    assert (second.step_id, second.tool.operation) == (step_id, "delete")
    # 上一轮的处理结果清空，新的现场接着存
    assert h.state["resolutions"] == {}
    (held,) = h.state["paused"]["nodes"]
    assert held["resume_data"] == {"operations": ["delete"], "before": "approved"}

    h.executor.resumes["ask"] = decided_script()
    h.decide((second.item_id, False))
    result = await h.resume()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"summary": "rejected"}
    assert [len(resumed.resolutions) for _node, resumed in h.executor.resumed] == [1, 1]
    starts = [data for data in await h.named(RunEventName.NODE_START) if data["node_id"] == "ask"]
    assert [data["step_id"] for data in starts] == [step_id] * 3
    ends = [data for data in await h.named(RunEventName.NODE_END) if data["node_id"] == "ask"]
    assert [data["status"] for data in ends] == ["paused", "paused", "succeeded"]
    assert h.steps.of("ask").status == StepStatus.SUCCEEDED


# ---------------------------------------------------------------- 截止时间与超时


async def test_timed_out_confirmations_are_handed_back_as_rejected() -> None:
    clock = PauseClock()
    h = pause_harness(
        _ask_graph(),
        scripts={"ask": confirm_script("create", "update")},
        resumes={"ask": decided_script()},
        clock=clock,
    )
    await h.start()
    clock.advance(29 * 60)
    assert len(h.expire()) == 2  # 还没到截止时间
    clock.advance(60)
    assert h.expire() == []

    result = await h.resume()
    assert result.outputs == {"summary": "timeout,timeout"}
    ((_node, resumed),) = h.executor.resumed
    assert [(item.approved, item.timed_out) for item in resumed.resolutions] == [(False, True)] * 2


async def test_human_input_takes_the_button_exit() -> None:
    h = pause_harness(_review_graph(), inputs={"topic": "差旅报销"})
    result = await h.start()

    assert result.status == RunStatus.PAUSED
    (item,) = h.pending()
    assert isinstance(item, HumanInputItem)
    assert (item.form.title, item.form.content) == ("审批", "请审批：差旅报销")
    assert [field.name for field in item.form.fields] == ["comment", "score"]
    default = item.form.fields[0].default
    assert default is not None
    assert default.value == "同意"
    assert [action.id for action in item.form.actions] == ["approve", "reject"]
    assert item.deadline_at == FAKE_NOW + timedelta(minutes=60)
    names = await h.names()
    assert names[-1] == "human_input.required"
    assert (await h.named(RunEventName.HUMAN_INPUT_REQUIRED))[0]["item_id"] == item.item_id

    assert h.submit(item.item_id, "approve", {"score": 4}) == []
    result = await h.resume()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"ok": "通过：同意/4", "late": None}
    statuses = h.steps.statuses()
    assert (statuses["hi"], statuses["ok"], statuses["late"]) == (
        "succeeded",
        "succeeded",
        "skipped",
    )
    assert h.steps.of("hi").output == {"comment": "同意", "score": 4, "action": "approve"}


async def test_human_input_timeout_takes_the_timeout_exit_with_defaults() -> None:
    clock = PauseClock()
    h = pause_harness(_review_graph(), inputs={"topic": "差旅报销"}, clock=clock)
    await h.start()
    clock.advance(60 * 60)
    assert h.expire() == []

    result = await h.resume()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"ok": None, "late": "超时：timeout/同意"}
    assert h.steps.of("hi").output == {"comment": "同意", "score": None, "action": "timeout"}
    assert h.steps.statuses()["ok"] == "skipped"


async def test_pause_time_is_not_counted_toward_the_run_timeout() -> None:
    clock = PauseClock()
    seen: dict[str, float] = {}

    def spend(ctx: NodeContext) -> None:
        clock.advance(20)

    def record(ctx: NodeContext) -> None:
        seen["remaining"] = ctx.remaining_seconds()
        seen["deadline"] = ctx.tool_call("call_1").deadline

    h = pause_harness(
        _ask_graph(),
        scripts={"ask": confirm_script("create", before=spend)},
        resumes={"ask": decided_script(before=record)},
        clock=clock,
    )
    await h.start()
    assert h.state["paused"]["remaining_ms"] == 10_000
    assert h.usage["active_ms"] == 20_000
    (item,) = h.pending()
    clock.advance(3600)  # 等了一小时才处理
    h.decide((item.item_id, True))
    resumed_at = clock()

    result = await h.resume()
    assert result.status == RunStatus.SUCCEEDED
    # 恢复后接着用暂停时剩下的 10 秒；工具调用的截止时间也不含暂停的一小时
    assert seen["remaining"] == pytest.approx(10.0)
    assert seen["deadline"] == pytest.approx(resumed_at + 10.0)
    assert result.elapsed_ms == 20_000


async def test_resume_does_not_get_a_fresh_timeout() -> None:
    """暂停前用完了全部 30 秒：恢复后立刻超时，而不是重新给 30 秒。"""
    clock = PauseClock()

    def spend(ctx: NodeContext) -> None:
        clock.advance(30)

    async def hang(node: PlannedNode, ctx: NodeContext, resumed: Any) -> NodeOutcome:
        await asyncio.Event().wait()
        raise AssertionError("不会走到这里")

    h = pause_harness(
        _ask_graph(),
        scripts={"ask": confirm_script("create", before=spend)},
        resumes={"ask": hang},
        clock=clock,
    )
    await h.start()
    assert h.state["paused"]["remaining_ms"] == 0
    (item,) = h.pending()
    h.decide((item.item_id, True))
    result = await asyncio.wait_for(h.resume(), WAIT_SECONDS)
    assert result.status == RunStatus.FAILED
    assert result.error is not None
    assert result.error.code == RunErrorCode.RUN_TIMEOUT
    assert h.steps.of("ask").status == StepStatus.CANCELLED


# ---------------------------------------------------------------- 暂停期间结束


async def test_cancel_while_a_node_waits_closes_the_held_step() -> None:
    started = asyncio.Event()
    h = pause_harness(
        _parallel_graph(),
        scripts={"a": confirm_script("create"), "b": blocking_script(started)},
    )
    paused = _watch(h, "a", StepStatus.PAUSED)
    running = asyncio.create_task(h.start())
    await asyncio.wait_for(paused.wait(), WAIT_SECONDS)
    await asyncio.wait_for(started.wait(), WAIT_SECONDS)
    assert h.current is not None
    h.current.cancel()
    result = await running

    assert result.status == RunStatus.CANCELLED
    assert result.pause is None
    statuses = h.steps.statuses()
    assert (statuses["a"], statuses["b"]) == ("cancelled", "cancelled")
    assert h.steps.of("a").ended_at is not None
    assert "tool.confirm_required" not in await h.names()


async def test_failure_while_a_node_waits_fails_the_run() -> None:
    async def broken(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        await asyncio.sleep(0)
        raise RuntimeError("坏了")

    h = pause_harness(_parallel_graph(), scripts={"a": confirm_script("create"), "b": broken})
    result = await h.start()
    assert result.status == RunStatus.FAILED
    assert result.error_node_id == "b"
    assert result.pause is None
    statuses = h.steps.statuses()
    assert (statuses["a"], statuses["b"]) == ("cancelled", "failed")


# ---------------------------------------------------------------- 流式转发的回复节点


async def test_streaming_answer_waits_with_its_source_and_continues_after_resume() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            {"id": "ask", "type": "llm"},
            {"id": "ans", "type": "answer", "config": {"text": "答：{{#ask.text#}}。"}},
        ],
        [("start", "ask"), ("ask", "ans")],
    )

    async def think(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        if ctx.streams_text():
            ctx.stream_text("先查一下")
        await asyncio.sleep(0)
        item = confirm_script("lookup")
        return await item(node, ctx)

    async def answer(node: PlannedNode, ctx: NodeContext, resumed: Any) -> NodeOutcome:
        if ctx.streams_text():
            ctx.stream_text("，查到了")
        await asyncio.sleep(0)
        outputs = {**default_outputs(node), "text": "先查一下，查到了"}
        return NodeOutcome(status="succeeded", outputs=outputs)

    h = pause_harness(
        graph, scripts={"ask": think}, resumes={"ask": answer}, inputs={"query": "问"}
    )
    result = await h.start()

    assert result.status == RunStatus.PAUSED
    assert h.steps.statuses() == {"start": "succeeded", "ask": "paused", "ans": "paused"}
    assert h.steps.of("ans").detail == {"text": "答：先查一下"}
    held = {node["node_id"]: node for node in h.state["paused"]["nodes"]}
    assert (held["ans"]["stream_source"], held["ans"]["relayed"]) == ("ask", "答：先查一下")
    assert held["ans"]["items"] == []
    names = await h.names()
    assert names[-1] == "tool.confirm_required"
    assert names.count("tool.confirm_required") == 1

    (item,) = h.pending()
    h.decide((item.item_id, True))
    result = await h.resume()
    assert result.status == RunStatus.SUCCEEDED
    assert result.answer == "答：先查一下，查到了。"
    deltas = await h.named(RunEventName.DELTA)
    assert "".join(data["text"] for data in deltas) == "答：先查一下，查到了。"
    assert {data["node_id"] for data in deltas} == {"ans"}
    assert h.steps.of("ans").detail == {"text": "答：先查一下，查到了。"}
    ans_ends = [data for data in await h.named(RunEventName.NODE_END) if data["node_id"] == "ans"]
    assert [data["status"] for data in ans_ends] == ["paused", "succeeded"]


# ---------------------------------------------------------------- 调试方式


def _debug_run(mode: DebugMode, **extra: Any) -> ClaimedRun:
    return ClaimedRun(
        id=ENGINE_RUN_ID,
        agent_id=uuid.uuid4(),
        agent_version_id=None,
        kind=AgentKind.TASK,
        debug=True,
        debug_session_id=uuid.uuid4(),
        conversation_id=None,
        created_by="usr_tester",
        inputs={},
        snapshot=None,
        created_at=FAKE_NOW,
        debug_mode=mode,
        debug_node_id="hi",
        **extra,
    )


async def test_single_node_debug_run_pauses_and_resumes() -> None:
    graph = _review_graph()
    run = _debug_run(DebugMode.SINGLE_NODE, node_inputs={"start.topic": "单测"})
    h = pause_harness(graph, point=start_point(run, graph, ENGINE_SYS, {}))
    # 恢复时按 plan_of 重新编译，得到同一个计划
    assert set(plan_of(run, graph).nodes) == set(h.plan.nodes) == {"hi"}
    result = await h.start()

    assert result.status == RunStatus.PAUSED
    (item,) = h.pending()
    assert isinstance(item, HumanInputItem)
    assert item.form.content == "请审批：单测"
    h.submit(item.item_id, "reject", {"score": 1})
    result = await h.resume()
    assert result.status == RunStatus.SUCCEEDED
    assert h.steps.statuses() == {"hi": "succeeded"}
    assert h.steps.of("hi").output == {"comment": "同意", "score": 1, "action": "reject"}


async def test_from_node_debug_run_pauses_and_resumes() -> None:
    graph = _review_graph()
    base = ResumePoint(
        pool={"start": {"topic": "沿用的"}},
        resume=Resume(GraphProgress({"start": ("out",)}, frozenset()), ready=("hi",)),
    )
    run = _debug_run(DebugMode.FROM_NODE, resume=base.to_state())
    h = pause_harness(graph, point=start_point(run, graph, ENGINE_SYS, {}))
    result = await h.start()

    assert result.status == RunStatus.PAUSED
    (item,) = h.pending()
    assert isinstance(item, HumanInputItem)
    assert item.form.content == "请审批：沿用的"
    assert "start" not in h.steps.statuses()  # 沿用的节点不执行、不记步骤
    h.submit(item.item_id, "approve", {"score": 5})
    result = await h.resume()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"ok": "通过：同意/5", "late": None}
    assert h.steps.statuses() == {
        "hi": "succeeded",
        "ok": "succeeded",
        "no": "skipped",
        "late": "skipped",
        "end": "succeeded",
    }


# ---------------------------------------------------------------- 真的工具节点

BINDING = "bind_crm"
CREATE = "create_order"


def _tool_harness() -> tuple[PauseHarness, FakeToolhub]:
    tool = {
        "id": "tool",
        "type": "tool",
        "config": {
            "binding_id": BINDING,
            "operation": CREATE,
            "arguments": {"title": {"ref": ["start", "topic"]}},
        },
    }
    graph = graph_of(
        AgentKind.TASK,
        [TOPIC_START, tool, _end(summary=("tool", "text"))],
        [("start", "tool"), ("tool", "end")],
    )
    toolhub = FakeToolhub(
        bindings={BINDING: (operation(BINDING, CREATE, side_effect=True, tool_name="CRM"),)},
        results={(BINDING, CREATE): tool_result("已建单 o_9")},
    )
    h = pause_harness(
        graph,
        inputs={"topic": "台灯"},
        toolhub=toolhub,
        bindings=recorded(BINDING, (CREATE,), confirm=(CREATE,)),
        real=frozenset({NodeType.TOOL}),
    )
    return h, toolhub


async def test_tool_node_calls_only_after_approval() -> None:
    h, toolhub = _tool_harness()
    result = await h.start()

    assert result.status == RunStatus.PAUSED
    (item,) = _confirmations(h)
    assert (item.tool.operation, item.tool.tool_name) == (CREATE, "CRM")
    assert item.tool.arguments == {"title": "台灯"}
    assert toolhub.calls == []
    step = h.steps.of("tool")
    assert step.detail is not None
    assert step.detail["tool_call"]["status"] == "pending"
    assert (await h.names())[-3:] == ["tool.call", "node.end", "tool.confirm_required"]

    h.decide((item.item_id, True))
    result = await h.resume()
    assert result.status == RunStatus.SUCCEEDED
    assert result.outputs == {"summary": "已建单 o_9"}
    ((binding, op, arguments, call_ctx),) = toolhub.calls
    assert (binding, op, arguments) == (BINDING, CREATE, {"title": "台灯"})
    assert call_ctx.step_id == str(step.id)
    final = h.steps.of("tool")
    assert final.detail is not None
    assert final.detail["tool_call"]["status"] == "succeeded"
    events = await h.names()
    resumed = events[events.index("tool.confirm_required") + 1 :]
    assert resumed[:3] == ["node.start", "tool.result", "node.end"]


async def test_tool_node_fails_when_rejected() -> None:
    h, toolhub = _tool_harness()
    await h.start()
    (item,) = h.pending()
    h.decide((item.item_id, False))
    result = await h.resume()

    assert result.status == RunStatus.FAILED
    assert result.error is not None
    assert (result.error.code, result.error_node_id) == (RunErrorCode.TOOL_REJECTED, "tool")
    assert toolhub.calls == []
    step = h.steps.of("tool")
    assert (step.status, step.error_code) == (StepStatus.FAILED, "TOOL_REJECTED")
    assert step.detail is not None
    assert step.detail["tool_call"]["status"] == "rejected"
