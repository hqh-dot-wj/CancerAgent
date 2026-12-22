"""按存下的进度接着调度、单节点的执行计划（docs/design/agent-v1.md 第 14.7、17 节），不连库。

- GraphState.resume：有结论的节点照原样记下，连线状态由它推出，ready 直接就绪，其余照常判定；
- 进度和起点能存进 run.state 再读回来，结构不对时读不出；
- 接着跑时沿用的节点不执行、不记步骤，后面的回复节点不等沿用的回复节点；
- 单节点的计划只有一个节点：任务型不要求走到结束节点，回答只在试的是回复节点时有；
- engine/modes.py 按调试方式初始化变量池。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from app.agent.dsl import Graph
from app.agent.enums import AgentKind
from app.core.redis import RunEventStream
from app.model_hub.domain import UsagePurpose
from app.runtime.engine.execution import ExecutionLimits, RunExecution, RunServices, RunSpec
from app.runtime.engine.modes import ResumeStateError, history_cutoff, start_point
from app.runtime.engine.plan import ExecutionPlan, PlanError, compile_plan, single_node_plan
from app.runtime.engine.pool import VariablePool
from app.runtime.engine.progress import GraphProgress, Resume, ResumePoint
from app.runtime.engine.publisher import EventPublisher
from app.runtime.engine.runs import ClaimedRun
from app.runtime.engine.scheduler import EdgeState, GraphState, NodeState
from app.runtime.enums import DebugMode, RunStatus
from tests.conftest import FakeAsyncRedis
from tests.helpers.runtime_fakes import (
    ENGINE_RUN_ID,
    ENGINE_SYS,
    RecordingSteps,
    ScriptedExecutor,
    UnusedModelHub,
    UnusedRetrieval,
    executor_lookup,
    graph_of,
    run_meta,
)
from tests.helpers.toolhub_fakes import UnusedToolhub

pytestmark = pytest.mark.unit

START = {"id": "start", "type": "start"}
LIMITS = ExecutionLimits(
    max_parallel=4, max_node_executions=100, timeout_seconds=30, max_run_tokens=100_000
)


def _template(node_id: str, text: str) -> dict[str, Any]:
    return {"id": node_id, "type": "template", "config": {"template": text}}


def _answer(node_id: str, text: str) -> dict[str, Any]:
    return {"id": node_id, "type": "answer", "config": {"text": text}}


def _branch() -> Graph:
    check = {
        "id": "check",
        "type": "if_else",
        "config": {
            "cases": [
                {
                    "id": "yes",
                    "condition": {
                        "items": [{"left": {"ref": ["start", "query"]}, "op": "not_empty"}]
                    },
                }
            ]
        },
    }
    return graph_of(
        AgentKind.CHAT,
        [START, check, _template("a", "A"), _template("b", "B"), _template("join", "J")],
        [
            ("start", "check"),
            ("check", "yes", "a"),
            ("check", "else", "b"),
            ("a", "join"),
            ("b", "join"),
        ],
    )


def _progress(done: dict[str, tuple[str, ...]], skipped: set[str] | None = None) -> GraphProgress:
    return GraphProgress(done, frozenset(skipped or set()))


# ---------------------------------------------------------------- GraphState


def test_resume_restores_results_and_derives_the_edges() -> None:
    state = GraphState(compile_plan(_branch()))
    point = Resume(_progress({"start": ("out",), "check": ("yes",)}, {"b"}), ready=("a",))
    ready, skipped = state.resume(point)
    assert (ready, skipped) == (["a"], [])
    assert state.status("start") is NodeState.DONE
    assert state.status("b") is NodeState.SKIPPED
    assert state.status("a") is NodeState.READY
    # start→check 通；check 的 yes 通、else 断；b 跳过后它的出线断；a→join 还没定
    assert [state.edge(i) for i in range(5)] == [
        EdgeState.LIVE,
        EdgeState.LIVE,
        EdgeState.DEAD,
        EdgeState.UNKNOWN,
        EdgeState.DEAD,
    ]
    assert state.complete("a", ("out",)) == (["join"], [])
    assert state.progress() == _progress(
        {"start": ("out",), "check": ("yes",), "a": ("out",)}, {"b"}
    )


def test_resume_settles_pending_nodes_whose_inputs_are_all_known() -> None:
    """暂停恢复（M2.3）时，入线已经全定、还没来得及跑的节点照常判定。"""
    state = GraphState(compile_plan(_branch()))
    point = Resume(_progress({"start": ("out",), "check": ()}), ready=())
    ready, skipped = state.resume(point)
    assert ready == []
    assert skipped == ["a", "b", "join"]
    # 不在计划里的 id 不管
    other = GraphState(compile_plan(_branch()))
    ready, _ = other.resume(Resume(_progress({"gone": ("out",)}, {"ghost"}), ready=("start",)))
    assert ready == ["start"]


def test_progress_and_resume_point_round_trip_through_state() -> None:
    progress = _progress({"start": ("out",), "check": ("yes", "else")}, {"b"})
    assert GraphProgress.from_state(progress.to_state()) == progress
    point = ResumePoint(
        pool={"start": {"query": "你好"}, "conv": {"topic": "x"}},
        resume=Resume(progress, ("a",)),
        history_before=datetime(2026, 12, 22, 9, 30, tzinfo=UTC),
    )
    assert ResumePoint.from_state(point.to_state()) == point
    assert progress.only(frozenset({"start", "b"})) == _progress({"start": ("out",)}, {"b"})


@pytest.mark.parametrize(
    "raw",
    [None, [], {"done": {}}, {"done": {"a": "out"}, "skipped": []}, {"done": [], "skipped": []}],
)
def test_malformed_progress_reads_as_none(raw: Any) -> None:
    assert GraphProgress.from_state(raw) is None
    assert ResumePoint.from_state({"pool": {}, "graph": raw, "ready": []}) is None


# ---------------------------------------------------------------- 接着跑


def _execution(
    plan: ExecutionPlan, pool: VariablePool, resume: Resume | None = None
) -> tuple[RunExecution, RecordingSteps, ScriptedExecutor, RunEventStream]:
    stream = RunEventStream(FakeAsyncRedis())
    executor = ScriptedExecutor()
    steps = RecordingSteps()
    meta = run_meta(
        run_id=str(ENGINE_RUN_ID), kind=plan.kind, debug=True, purpose=UsagePurpose.AGENT_DEBUG
    )
    spec = RunSpec(
        run_id=ENGINE_RUN_ID,
        meta=meta,
        plan=plan,
        pool=pool,
        history=(),
        limits=LIMITS,
        resume=resume,
    )
    services = RunServices(
        publisher=EventPublisher(stream, str(ENGINE_RUN_ID)),
        steps=steps,
        model_hub=UnusedModelHub(),
        retrieval=UnusedRetrieval(),
        toolhub=UnusedToolhub(),
        executors=executor_lookup(executor),
    )
    return RunExecution(spec, services), steps, executor, stream


async def _deltas(stream: RunEventStream) -> list[tuple[str, str]]:
    rows = await stream.read(str(ENGINE_RUN_ID), count=1000)
    return [(row.data["node_id"], row.data["text"]) for row in rows if row.event_type == "delta"]


async def test_resumed_nodes_are_not_run_again() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            _template("t", "问：{{#start.query#}}"),
            _answer("first", "{{#t.output#}}"),
            _template("again", "再{{#t.output#}}"),
            _answer("second", "{{#again.output#}}"),
        ],
        [("start", "t"), ("t", "first"), ("t", "again"), ("again", "second")],
    )
    pool = VariablePool.from_state(
        {"start": {"query": "报销", "files": []}, "t": {"output": "问：报销"}}
    )
    progress = _progress({"start": ("out",), "t": ("out",), "first": ()})
    execution, steps, executor, stream = _execution(
        compile_plan(graph), pool, Resume(progress, ("again",))
    )
    result = await execution.execute()
    assert result.status == RunStatus.SUCCEEDED
    assert steps.statuses() == {"again": "succeeded", "second": "succeeded"}
    assert executor.calls == []
    # 沿用的回复节点 first 这次不推送，也不挡着 second；回答只有这次产生的
    assert await _deltas(stream) == [("second", "再问：报销")]
    assert result.answer == "再问：报销"
    assert result.usage["node_executions"] == 2
    assert result.progress is not None
    assert set(result.progress.done) == {"start", "t", "first", "again", "second"}


# ---------------------------------------------------------------- 单节点


def test_single_node_plan_has_only_that_node() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _template("t", "{{#start.query#}}"), _answer("ans", "{{#t.output#}}")],
        [("start", "t"), ("t", "ans")],
        conversation=[{"name": "topic", "type": "string"}],
    )
    plan = single_node_plan(graph, "ans")
    assert set(plan.nodes) == {"ans"}
    assert (plan.edges, plan.answers, plan.partial) == ((), ("ans",), True)
    assert plan.inputs["ans"] == (("t", "output"),)
    assert [variable.name for variable in plan.conversation] == ["topic"]
    with pytest.raises(PlanError):
        single_node_plan(graph, "missing")


async def test_single_node_task_run_does_not_need_the_end_node() -> None:
    graph = graph_of(
        AgentKind.TASK,
        [START, _template("t", "关于{{#start.topic#}}"), {"id": "end", "type": "end"}],
        [("start", "t"), ("t", "end")],
    )
    pool = VariablePool.from_state({"start": {"topic": "报销"}})
    execution, steps, _executor, _stream = _execution(single_node_plan(graph, "t"), pool)
    result = await execution.execute()
    assert (result.status, result.error, result.outputs) == (RunStatus.SUCCEEDED, None, None)
    assert steps.statuses() == {"t": "succeeded"}
    assert result.pool["t"] == {"output": "关于报销"}
    # 整张图没走到结束节点照样失败，见 test_runtime_scheduler.py


async def test_single_node_answer_only_when_trying_an_answer_node() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _template("t", "问：{{#start.query#}}"), _answer("ans", "答：{{#t.output#}}")],
        [("start", "t"), ("t", "ans")],
    )
    pool = VariablePool.from_state({"start": {"query": "报销"}, "t": {"output": "问：报销"}})
    template, _, _, _ = _execution(single_node_plan(graph, "t"), pool)
    assert (await template.execute()).answer is None
    answer, _, _, stream = _execution(single_node_plan(graph, "ans"), pool)
    assert (await answer.execute()).answer == "答：问：报销"
    assert await _deltas(stream) == [("ans", "答：问：报销")]


# ---------------------------------------------------------------- 变量池的初值


def _claimed(kind: AgentKind, mode: DebugMode, **extra: Any) -> ClaimedRun:
    values: dict[str, Any] = {
        "id": ENGINE_RUN_ID,
        "agent_id": uuid.uuid4(),
        "agent_version_id": None,
        "kind": kind,
        "debug": True,
        "debug_session_id": uuid.uuid4(),
        "conversation_id": None,
        "created_by": "usr_tester",
        "inputs": {},
        "snapshot": None,
        "created_at": datetime(2026, 12, 22, 10, 0, tzinfo=UTC),
        "debug_mode": mode,
    }
    values.update(extra)
    return ClaimedRun(**values)


def _chat_graph() -> Graph:
    return graph_of(
        AgentKind.CHAT,
        [
            START,
            _template("t", "{{#sys.user_name#}}{{#conv.topic#}}{{#conv.count#}}{{#start.query#}}"),
            {"id": "llm", "type": "llm", "config": {"prompt": "{{#t.output#}}"}},
            _answer("ans", "{{#llm.text#}}"),
        ],
        [("start", "t"), ("t", "llm"), ("llm", "ans")],
        conversation=[
            {"name": "topic", "type": "string", "default": {"value": "无"}},
            {"name": "count", "type": "number"},
        ],
    )


def test_single_node_pool_fills_what_the_node_uses() -> None:
    run = _claimed(
        AgentKind.CHAT,
        DebugMode.SINGLE_NODE,
        debug_node_id="t",
        node_inputs={"conv.count": 3},
    )
    start = start_point(run, _chat_graph(), ENGINE_SYS, {"topic": "报销", "count": 1})
    assert start.resume is None
    assert set(start.plan.nodes) == {"t"}
    pool = start.pool.to_state()
    assert pool["sys"] == ENGINE_SYS
    # 填了的会话变量盖过会话里的值，没填的照常取会话里的
    assert pool["conv"] == {"topic": "报销", "count": 3}
    # 用到的其余变量没填的是 null，用不到的不放
    assert pool["start"] == {"query": None}
    assert set(pool) == {"sys", "conv", "start"}


def test_from_node_pool_comes_from_the_resume_point() -> None:
    progress = _progress({"start": ("out",), "t": ("out",)})
    point = ResumePoint(
        pool={
            "start": {"query": "旧问题", "files": []},
            "t": {"output": "旧模板"},
            "conv": {"topic": "上次", "count": "不是数字", "gone": 1},
        },
        resume=Resume(progress, ("llm",)),
        history_before=datetime(2026, 12, 22, 9, 0, tzinfo=UTC),
    )
    run = _claimed(
        AgentKind.CHAT,
        DebugMode.FROM_NODE,
        debug_node_id="llm",
        resume=point.to_state(),
        inputs={"query": "旧问题", "files": []},
    )
    start = start_point(run, _chat_graph(), ENGINE_SYS, {"topic": "会话里的值不用"})
    assert start.resume == point.resume
    pool = start.pool.to_state()
    assert pool["sys"] == ENGINE_SYS
    assert pool["t"] == {"output": "旧模板"}
    # 会话变量按当前的声明再校一遍：类型不对的用默认值，已经删掉的不带
    assert pool["conv"] == {"topic": "上次", "count": None}
    assert history_cutoff(run) == point.history_before
    assert history_cutoff(_claimed(AgentKind.CHAT, DebugMode.FULL)) is None


def test_from_node_at_the_start_refills_its_inputs() -> None:
    point = ResumePoint(pool={"conv": {}}, resume=Resume(_progress({}), ("start",)))
    run = _claimed(
        AgentKind.CHAT,
        DebugMode.FROM_NODE,
        debug_node_id="start",
        resume=point.to_state(),
        inputs={"query": "再来", "files": []},
    )
    pool = start_point(run, _chat_graph(), ENGINE_SYS, {}).pool.to_state()
    assert pool["start"] == {"query": "再来", "files": []}


def test_broken_mode_state_is_an_error() -> None:
    graph = _chat_graph()
    with pytest.raises(ResumeStateError):
        start_point(
            _claimed(AgentKind.CHAT, DebugMode.FROM_NODE, resume={"pool": 1}), graph, {}, {}
        )
    with pytest.raises(ResumeStateError):
        start_point(_claimed(AgentKind.CHAT, DebugMode.SINGLE_NODE), graph, {}, {})
    with pytest.raises(PlanError):
        start_point(
            _claimed(AgentKind.CHAT, DebugMode.SINGLE_NODE, debug_node_id="gone"), graph, {}, {}
        )
