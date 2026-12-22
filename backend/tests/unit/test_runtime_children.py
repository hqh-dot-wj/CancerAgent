"""子运行：调用前的兜底、调用关系、截止时间和取消开关、不能暂停（agent-v1.md 第 28.5 节）。

建行、认领、跑完和父节点取消时的收尾连着库，见 tests/integration/test_runtime_children_pg.py。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from app.agent.enums import AgentKind
from app.agent.service import AgentIo
from app.model_hub.domain import UsagePurpose
from app.runtime.engine import EngineDeps
from app.runtime.engine.children import (
    PAUSE_UNSUPPORTED_MESSAGE,
    ChildControl,
    EngineChildRuns,
    no_pause,
)
from app.runtime.engine.context import (
    AgentCall,
    NodeContext,
    NodeError,
    NodeExecutionError,
    NodeExecutor,
    NodeOutcome,
    PlannedNode,
    ResumeInput,
    StepUsage,
)
from app.runtime.engine.prepare import Initiator, Lineage, build_meta
from app.runtime.engine.runs import ClaimedRun
from app.runtime.enums import RunErrorCode
from tests.helpers.agent_seed import make_snapshot
from tests.helpers.runtime_fakes import (
    TEST_PRINCIPAL,
    FakeNodeContext,
    graph_of,
    planned,
    run_meta,
)

pytestmark = pytest.mark.unit

VERSION = "01940000-0000-7000-8000-0000000000b1"
TARGET = AgentIo(
    agent_id="01940000-0000-7000-8000-0000000000a1",
    version_id=VERSION,
    name="周报生成",
    description="",
    kind=AgentKind.TASK,
    inputs=(),
    outputs=(),
)


class _NoDatabase:
    """调用前就该拦下的：一碰库就是测试失败。"""

    def __call__(self) -> Any:
        raise AssertionError("这个测试不该开会话")


async def _never_start(*_args: Any) -> Any:
    raise AssertionError("这个测试不该跑子运行")


def _children() -> EngineChildRuns:
    deps = cast(EngineDeps, type("Deps", (), {"session_factory": _NoDatabase()})())
    return EngineChildRuns(deps, _never_start)


@pytest.mark.parametrize(
    ("meta", "message"),
    [
        (run_meta(), "快照里没有调用点 sub 锁定的版本"),
        (
            run_meta(subflows={"sub": VERSION}, targets={VERSION: TARGET}, call_depth=2),
            "子流程的调用链超过 2 层",
        ),
        (run_meta(subflows={"sub": VERSION}), "子流程的目标智能体或这个版本已经不存在"),
    ],
)
async def test_calls_are_refused_before_a_child_exists(meta: Any, message: str) -> None:
    with pytest.raises(NodeExecutionError) as caught:
        await _children().call(meta, AgentCall("sub", {}), remaining_seconds=60)
    assert (caught.value.code, caught.value.message) == (RunErrorCode.SUBFLOW_FAILED, message)


# ---------------------------------------------------------------- 调用关系


def _claimed(**overrides: Any) -> ClaimedRun:
    values: dict[str, Any] = {
        "id": uuid.UUID(int=7),
        "agent_id": uuid.UUID(TARGET.agent_id),
        "agent_version_id": uuid.UUID(VERSION),
        "kind": AgentKind.TASK,
        "debug": False,
        "debug_session_id": None,
        "conversation_id": None,
        "created_by": TEST_PRINCIPAL.user_id,
        "inputs": {},
        "snapshot": None,
        "created_at": datetime(2026, 12, 22, tzinfo=UTC),
    }
    values.update(overrides)
    return ClaimedRun(**values)


INITIATOR = Initiator(principal=TEST_PRINCIPAL, department_id="grp_dev", department_names=())
SNAPSHOT = make_snapshot(
    graph_of(AgentKind.TASK, [{"id": "start", "type": "start"}], []),
    published_by=TEST_PRINCIPAL.user_id,
).model_copy(update={"subflows": {"sub": VERSION}})


def test_top_level_runs_start_the_chain() -> None:
    meta = build_meta(_claimed(), INITIATOR, SNAPSHOT, targets={VERSION: TARGET})
    assert (meta.call_depth, meta.parent_run_id) == (0, None)
    assert meta.purpose == UsagePurpose.AGENT_TASK
    assert meta.subflows == {"sub": VERSION}
    assert meta.targets == {VERSION: TARGET}


def test_children_take_the_lineage() -> None:
    """计量用途同父运行：对话里调了任务型子流程，仍按 chat 计。"""
    lineage = Lineage("parent-run", 1, UsagePurpose.CHAT)
    meta = build_meta(_claimed(), INITIATOR, SNAPSHOT, lineage=lineage)
    assert (meta.call_depth, meta.parent_run_id, meta.purpose) == (
        1,
        "parent-run",
        UsagePurpose.CHAT,
    )
    assert meta.conversation_id is None


# ---------------------------------------------------------------- 截止时间与取消


class _Execution:
    def __init__(self) -> None:
        self.cancelled = 0

    def cancel(self) -> None:
        self.cancelled += 1


def _control(deadline: float, now: float) -> ChildControl:
    lineage = Lineage("parent-run", 1, UsagePurpose.AGENT_DEBUG)
    return ChildControl(lineage, deadline=deadline, clock=lambda: now)


def test_the_timeout_is_capped_by_the_parent() -> None:
    assert _control(deadline=130.0, now=100.0).timeout(300) == pytest.approx(30.0)
    assert _control(deadline=130.0, now=100.0).timeout(10) == pytest.approx(10.0)
    assert _control(deadline=90.0, now=100.0).timeout(300) == 0.0


def test_a_cancel_before_attaching_stops_the_child_at_once() -> None:
    control = _control(deadline=130.0, now=100.0)
    control.cancel()
    execution = _Execution()
    control.attach(execution)
    assert execution.cancelled == 1


def test_a_cancel_after_attaching_reaches_the_execution() -> None:
    control = _control(deadline=130.0, now=100.0)
    execution = _Execution()
    control.attach(execution)
    assert execution.cancelled == 0
    control.cancel()
    assert execution.cancelled == 1


# ---------------------------------------------------------------- 不能暂停


class _Pausing:
    def __init__(self, status: str) -> None:
        self.status = status
        self.resumed = 0

    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        usage = StepUsage(input_tokens=5)
        if self.status == "paused":
            return NodeOutcome(status="paused", usage=usage, detail={"tool_calls": []})
        return NodeOutcome(status="succeeded", outputs={"text": "好"}, usage=usage)

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resumed: ResumeInput
    ) -> NodeOutcome:
        self.resumed += 1
        return NodeOutcome(status="succeeded")


def _wrapped(inner: _Pausing) -> NodeExecutor:
    return no_pause(lambda _node_type: cast(NodeExecutor, inner))(_node().type)


def _node() -> PlannedNode:
    graph = graph_of(AgentKind.TASK, [{"id": "start", "type": "start"}], [])
    return planned(graph.nodes[0], AgentKind.TASK)


async def test_a_pause_in_a_child_fails_the_node() -> None:
    outcome = await _wrapped(_Pausing("paused")).run(_node(), FakeNodeContext())
    assert outcome.status == "failed"
    assert outcome.error == NodeError(RunErrorCode.PAUSE_UNSUPPORTED, PAUSE_UNSUPPORTED_MESSAGE)
    # 用量、详情照带，步骤里看得到暂停前做了什么
    assert outcome.usage == StepUsage(input_tokens=5)
    assert outcome.detail == {"tool_calls": []}


async def test_other_outcomes_pass_through() -> None:
    inner = _Pausing("succeeded")
    wrapped = _wrapped(inner)
    outcome = await wrapped.run(_node(), FakeNodeContext())
    assert (outcome.status, dict(outcome.outputs)) == ("succeeded", {"text": "好"})
    await wrapped.resume(_node(), FakeNodeContext(), ResumeInput(data={}, resolutions=()))
    assert inner.resumed == 1
