"""子运行的集成测试（docs/design/agent-v1.md 第 28.4、28.5 节）。

用真实的 PostgreSQL：

- 子流程节点建一行子运行（parent_run_id、锁定的版本、目标的类型，发起人、debug 同父运行，
  没有会话），在当前进程里跑完；事件发到子运行自己的流，结果按 output_fields 交回；
- 调试的子运行带快照、通过表上的约束，不进调试运行列表，也不占并发名额；
- 计量用途同父运行、深度加 1；用量计入父步骤和父运行，父运行的 token 上限把它算上；
- 子运行里要暂停按 PAUSE_UNSUPPORTED 失败；父运行被取消、超时时子运行跟着结束；
- 调用链超过 2 层直接失败；输入不合目标的声明不建子运行；
- 智能体工具同样跑子运行，tool.call、tool.result 带 agent_id、child_run_id。

模型类节点用 runtime_fakes 的脚本替身（替换 launcher 里的 executor_for）；子流程、智能体节点
和纯逻辑节点用真的执行器。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dsl import Graph, NodeType, Snapshot, SnapshotLimits
from app.agent.enums import AgentKind
from app.agent.tables import AgentTable, AgentVersionTable
from app.core.config import Settings
from app.core.redis import RunEventStream
from app.iam.ports import NewUser
from app.iam.repo import SqlAlchemyIamStore
from app.model_hub.domain import (
    ChatRequest,
    ChatResponse,
    ToolCallPart,
    ToolResultPart,
    UsagePurpose,
)
from app.runtime import engine, repo
from app.runtime.engine import EngineDeps
from app.runtime.engine import launcher as launcher_module
from app.runtime.engine.context import (
    NodeContext,
    NodeError,
    NodeOutcome,
    PlannedNode,
    RunMeta,
    StepUsage,
)
from app.runtime.engine.events import PendingForm, PendingFormAction
from app.runtime.enums import RunStatus
from app.runtime.nodes import executor_for as real_executor_for
from app.runtime.tables import RunStepTable, RunTable
from tests.conftest import FakeAsyncRedis
from tests.helpers.agent_seed import TEST_LIMITS, make_snapshot, seed_agent, seed_run, seed_version
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.runtime_fakes import (
    LOGIC_NODE_TYPES,
    ScriptedExecutor,
    UnusedModelHub,
    UnusedRetrieval,
    blocking_script,
    default_outputs,
    graph_of,
)
from tests.helpers.runtime_harness_fakes import routed_response
from tests.helpers.toolhub_fakes import UnusedToolhub

pytestmark = pytest.mark.integration

WAIT_SECONDS = 10
REAL_TYPES = LOGIC_NODE_TYPES | {NodeType.SUBFLOW, NodeType.AGENT}
TOPIC_INPUT = {"name": "topic", "type": "string", "label": "主题", "required": True}


async def _allow(session: AsyncSession, snapshot: Snapshot, agent_id: str) -> NodeError | None:
    return None


@dataclass
class Env:
    factory: async_sessionmaker[AsyncSession]
    deps: EngineDeps
    user_id: str
    metas: list[RunMeta] = field(default_factory=list)

    async def events(self, run_id: uuid.UUID | str) -> list[tuple[str, dict[str, Any]]]:
        rows = await self.deps.events.read(str(run_id), count=10_000)
        return [(row.event_type, row.data) for row in rows]

    async def run(self, run_id: uuid.UUID | str) -> RunTable:
        async with self.factory() as session:
            row = await session.get(RunTable, uuid.UUID(str(run_id)))
            assert row is not None
            return row

    async def steps(self, run_id: uuid.UUID | str) -> dict[str, RunStepTable]:
        async with self.factory() as session:
            stmt = select(RunStepTable).where(RunStepTable.run_id == uuid.UUID(str(run_id)))
            rows = (await session.execute(stmt)).scalars().all()
        return {row.node_id: row for row in rows}

    async def children(self, parent_id: uuid.UUID | str) -> list[RunTable]:
        async with self.factory() as session:
            stmt = select(RunTable).where(RunTable.parent_run_id == uuid.UUID(str(parent_id)))
            return list((await session.execute(stmt)).scalars().all())

    async def publish(
        self,
        graph: Graph,
        *,
        name: str = "测试智能体",
        subflows: dict[str, str] | None = None,
        limits: SnapshotLimits = TEST_LIMITS,
    ) -> tuple[AgentTable, AgentVersionTable]:
        """建智能体和它的当前版本；subflows 写进版本的快照。"""
        snapshot = _snapshot(graph, self.user_id, subflows=subflows, limits=limits)
        async with self.factory() as session:
            agent = await seed_agent(
                session, owner_id=self.user_id, kind=graph.kind, name=name, graph=graph
            )
            version = await seed_version(session, agent, snapshot=snapshot)
            await session.commit()
        return agent, version

    async def formal(
        self, agent: AgentTable, version: AgentVersionTable, **inputs: Any
    ) -> uuid.UUID:
        async with self.factory() as session:
            run = await seed_run(
                session, agent, created_by=self.user_id, version=version, inputs=inputs
            )
            await session.commit()
        return run.id

    async def debug(self, graph: Graph, *, subflows: dict[str, str], **inputs: Any) -> uuid.UUID:
        """调试运行（带调试会话）：临时快照（带 subflows）在 state.snapshot。"""
        snapshot = _snapshot(graph, self.user_id, subflows=subflows)
        async with self.factory() as session:
            agent = await seed_agent(session, owner_id=self.user_id, kind=graph.kind, graph=graph)
            run = await seed_run(
                session,
                agent,
                created_by=self.user_id,
                debug_session_id=uuid.uuid4(),
                state={"snapshot": snapshot.model_dump(mode="json")},
                inputs=inputs,
            )
            await session.commit()
        return run.id


def _snapshot(
    graph: Graph,
    user_id: str,
    *,
    subflows: dict[str, str] | None = None,
    limits: SnapshotLimits = TEST_LIMITS,
) -> Snapshot:
    snapshot = make_snapshot(graph, published_by=user_id, limits=limits)
    return snapshot.model_copy(update={"subflows": dict(subflows or {})})


@pytest.fixture
async def env(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> AsyncIterator[Env]:
    async with pg_session_factory() as session:
        store = SqlAlchemyIamStore(session)
        user = await store.create_user(
            NewUser(
                username="caller",
                display_name="调用人",
                password_hash="argon2-hash",
                must_change_password=False,
            )
        )
        await session.commit()
    deps = EngineDeps(
        settings=test_settings,
        session_factory=pg_session_factory,
        events=RunEventStream(FakeAsyncRedis()),
        model_hub=UnusedModelHub(),
        retrieval=UnusedRetrieval(),
        toolhub=UnusedToolhub(),
        access_check=_allow,
    )
    yield Env(pg_session_factory, deps, user.id)


def _scripted(monkeypatch: pytest.MonkeyPatch, **scripts: Any) -> ScriptedExecutor:
    """模型类节点换成脚本替身；子流程、智能体节点和纯逻辑节点用真的执行器。"""
    fake = ScriptedExecutor(scripts)

    def lookup(node_type: NodeType) -> Any:
        return real_executor_for(node_type) if node_type in REAL_TYPES else fake

    monkeypatch.setattr(launcher_module, "executor_for", lookup)
    return fake


def _probe(env: Env, *, usage: StepUsage | None = None) -> Any:
    """子运行里的模型节点替身：记下 RunMeta，按 usage 记账，输出 text。"""

    async def run(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        env.metas.append(ctx.meta)
        if usage is not None:
            ctx.charge_tokens(usage)
        return NodeOutcome(status="succeeded", outputs=default_outputs(node))

    return run


# ---------------------------------------------------------------- 图


def _report_graph(*, middle: Sequence[dict[str, Any]] = ()) -> Graph:
    """任务型目标：start(topic) → 中间的节点 → t → end(report = t.output)。"""
    chain = ["start", *(item["id"] for item in middle), "t"]
    return graph_of(
        AgentKind.TASK,
        [
            {"id": "start", "type": "start", "config": {"inputs": [TOPIC_INPUT]}},
            *middle,
            {"id": "t", "type": "template", "config": {"template": "报告：{{#start.topic#}}"}},
            {
                "id": "end",
                "type": "end",
                "config": {"outputs": [{"name": "report", "value": {"ref": ["t", "output"]}}]},
            },
        ],
        [*zip(chain, chain[1:], strict=False), ("t", "end")],
    )


def _subflow(agent_id: str, topic: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": "sub",
        "type": "subflow",
        "config": {
            "agent_id": agent_id,
            "inputs": {"topic": topic or {"ref": ["start", "topic"]}},
            "output_fields": [
                {"name": "report", "type": "string"},
                {"name": "missing", "type": "string"},
            ],
        },
    }


def _task_caller(agent_id: str, topic: dict[str, Any] | None = None) -> Graph:
    """任务型父运行：start(topic) → sub → end(result = sub.report)。"""
    return graph_of(
        AgentKind.TASK,
        [
            {"id": "start", "type": "start", "config": {"inputs": [TOPIC_INPUT]}},
            _subflow(agent_id, topic),
            {
                "id": "end",
                "type": "end",
                "config": {"outputs": [{"name": "result", "value": {"ref": ["sub", "report"]}}]},
            },
        ],
        [("start", "sub"), ("sub", "end")],
    )


def _chat_caller(agent_id: str) -> Graph:
    """对话型父运行：用户问题交给子流程，回复它的 report。"""
    return graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start"},
            _subflow(agent_id, {"ref": ["start", "query"]}),
            {"id": "ans", "type": "answer", "config": {"text": "{{#sub.report#}}"}},
        ],
        [("start", "sub"), ("sub", "ans")],
    )


def _names(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [name for name, _data in events]


# ---------------------------------------------------------------- 子流程


async def test_a_subflow_runs_a_child_and_returns_its_outputs(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scripted(monkeypatch, probe=_probe(env))
    probe = {"id": "probe", "type": "llm"}
    target, target_version = await env.publish(_report_graph(middle=[probe]), name="周报生成")
    caller, caller_version = await env.publish(
        _chat_caller(str(target.id)), subflows={"sub": str(target_version.id)}
    )
    run_id = await env.formal(caller, caller_version, query="三月")
    await engine.start(run_id, env.deps)

    parent = await env.run(run_id)
    assert (parent.status, parent.answer) == (RunStatus.SUCCEEDED.value, "报告：三月")
    (child,) = await env.children(run_id)
    assert child.status == RunStatus.SUCCEEDED.value
    assert (child.agent_id, child.agent_version_id) == (target.id, target_version.id)
    assert (child.kind, child.debug, child.created_by) == ("task", False, env.user_id)
    assert (child.conversation_id, child.debug_session_id, child.debug_mode) == (None, None, None)
    assert child.inputs == {"topic": "三月"}
    assert child.outputs == {"report": "报告：三月"}
    # 正式的子运行按版本取快照，不另存
    assert "snapshot" not in child.state

    step = (await env.steps(run_id))["sub"]
    assert step.detail == {"child_run_id": str(child.id)}
    assert step.output == {"report": "报告：三月", "missing": None}

    # 事件发到子运行自己的流；父运行的流里没有子运行的节点
    child_events = await env.events(child.id)
    assert _names(child_events)[0] == "run.start"
    assert child_events[0][1]["agent_version_id"] == str(target_version.id)
    assert _names(child_events)[-1] == "run.end"
    parent_nodes = {data.get("node_id") for _name, data in await env.events(run_id)}
    assert "probe" not in parent_nodes

    # 计量用途同父运行（对话里调了任务型），深度加 1，没有会话
    (meta,) = env.metas
    assert (meta.purpose, meta.call_depth, meta.parent_run_id) == (
        UsagePurpose.CHAT,
        1,
        str(run_id),
    )
    assert (meta.conversation_id, meta.agent_version_id) == (None, str(target_version.id))


async def test_debug_children_keep_their_snapshot_and_stay_out_of_lists(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scripted(monkeypatch)
    answer = "{{#conv.topic#}}|{{#start.query#}}|{{#sys.conversation_id#}}"
    hr = graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start"},
            {"id": "ans", "type": "answer", "config": {"text": answer}},
        ],
        [("start", "ans")],
        conversation=[{"name": "topic", "type": "string", "default": {"value": "无"}}],
    )
    target, target_version = await env.publish(hr, name="人事助手")
    caller = graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start"},
            {
                "id": "sub",
                "type": "subflow",
                "config": {
                    "agent_id": str(target.id),
                    "inputs": {"query": {"ref": ["start", "query"]}},
                    "output_fields": [{"name": "text", "type": "string"}],
                },
            },
            {"id": "ans", "type": "answer", "config": {"text": "人事说：{{#sub.text#}}"}},
        ],
        [("start", "sub"), ("sub", "ans")],
    )
    run_id = await env.debug(caller, subflows={"sub": str(target_version.id)}, query="年假")
    await engine.start(run_id, env.deps)

    parent = await env.run(run_id)
    # 子运行没有会话：会话变量用默认值，sys.conversation_id 为空
    assert (parent.status, parent.answer) == (RunStatus.SUCCEEDED.value, "人事说：无|年假|")
    (child,) = await env.children(run_id)
    assert (child.debug, child.kind, child.agent_version_id) == (True, "chat", target_version.id)
    assert (child.debug_session_id, child.debug_mode) == (None, None)
    assert child.state["snapshot"]["kind"] == "chat"

    async with env.factory() as session:
        listed = await repo.list_debug_runs(
            session,
            agent_id=target.id,
            user_id=env.user_id,
            debug_session_id=None,
            cursor=None,
            limit=20,
        )
        assert (listed.rows, listed.total) == ([], 0)
        # 跑着的子运行也不占调试的并发名额：只算顶层的那一个
        await session.execute(
            update(RunTable)
            .where(RunTable.id == child.id)
            .values(status=RunStatus.RUNNING.value, heartbeat_at=func.now(), ended_at=None)
        )
        await seed_run(
            session,
            target,
            created_by=env.user_id,
            status=RunStatus.RUNNING,
            state={"snapshot": child.state["snapshot"]},
        )
        assert await repo.count_active_debug_runs(session, env.user_id) == 1


async def test_child_usage_counts_for_the_parent(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = StepUsage(input_tokens=100, output_tokens=20, cost_cny=0.01)
    _scripted(monkeypatch, probe=_probe(env, usage=usage))
    target, target_version = await env.publish(
        _report_graph(middle=[{"id": "probe", "type": "llm"}])
    )
    caller, caller_version = await env.publish(
        _task_caller(str(target.id)), subflows={"sub": str(target_version.id)}
    )
    run_id = await env.formal(caller, caller_version, topic="三月")
    await engine.start(run_id, env.deps)

    parent = await env.run(run_id)
    assert parent.status == RunStatus.SUCCEEDED.value
    assert parent.outputs == {"result": "报告：三月"}
    assert (parent.usage["input_tokens"], parent.usage["output_tokens"]) == (100, 20)
    step = (await env.steps(run_id))["sub"]
    assert step.usage is not None
    assert (step.usage["input_tokens"], step.usage["output_tokens"]) == (100, 20)
    (child,) = await env.children(run_id)
    assert (child.usage["input_tokens"], child.usage["output_tokens"]) == (100, 20)
    # 任务型父运行：子运行按 agent_task 计
    assert env.metas[0].purpose == UsagePurpose.AGENT_TASK


async def test_the_parent_token_limit_counts_the_child(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scripted(monkeypatch, probe=_probe(env, usage=StepUsage(input_tokens=80, output_tokens=40)))
    target, target_version = await env.publish(
        _report_graph(middle=[{"id": "probe", "type": "llm"}])
    )
    tight = TEST_LIMITS.model_copy(update={"max_run_tokens": 100})
    caller, caller_version = await env.publish(
        _task_caller(str(target.id)), subflows={"sub": str(target_version.id)}, limits=tight
    )
    run_id = await env.formal(caller, caller_version, topic="三月")
    await engine.start(run_id, env.deps)

    parent = await env.run(run_id)
    assert (parent.status, parent.error_code) == ("failed", "TOKEN_LIMIT_EXCEEDED")
    (child,) = await env.children(run_id)
    # 子运行自己的上限是它自己的，它照常成功
    assert child.status == RunStatus.SUCCEEDED.value
    assert (await env.steps(run_id))["sub"].detail == {"child_run_id": str(child.id)}


async def test_a_pause_in_the_child_fails_the_subflow(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ask(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        form = PendingForm(
            title="补充信息", content="", actions=[PendingFormAction(id="ok", label="好")]
        )
        item = ctx.pending_input(form, 5)
        return NodeOutcome(status="paused", pending=(item,), resume_data={})

    _scripted(monkeypatch, ask=ask)
    target, target_version = await env.publish(_report_graph(middle=[{"id": "ask", "type": "llm"}]))
    caller, caller_version = await env.publish(
        _task_caller(str(target.id)), subflows={"sub": str(target_version.id)}
    )
    run_id = await env.formal(caller, caller_version, topic="三月")
    await engine.start(run_id, env.deps)

    (child,) = await env.children(run_id)
    assert (child.status, child.error_code) == ("failed", "PAUSE_UNSUPPORTED")
    assert (await env.steps(child.id))["ask"].error_code == "PAUSE_UNSUPPORTED"
    parent = await env.run(run_id)
    assert (parent.status, parent.error_code) == ("failed", "SUBFLOW_FAILED")
    assert parent.error_message == "子运行失败（PAUSE_UNSUPPORTED）：子运行里的节点不能暂停"
    assert (await env.steps(run_id))["sub"].detail == {"child_run_id": str(child.id)}


async def test_invalid_inputs_do_not_create_a_child(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scripted(monkeypatch)
    target, target_version = await env.publish(_report_graph())
    caller, caller_version = await env.publish(
        _task_caller(str(target.id), {"value": ""}), subflows={"sub": str(target_version.id)}
    )
    run_id = await env.formal(caller, caller_version, topic="三月")
    await engine.start(run_id, env.deps)

    parent = await env.run(run_id)
    assert (parent.status, parent.error_code) == ("failed", "SUBFLOW_FAILED")
    assert parent.error_message == "子运行的输入不符合要求：缺少必填输入：主题"
    assert await env.children(run_id) == []


async def test_formal_chat_children_have_no_conversation(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """任务型正式运行调对话型：子运行是正式的对话型运行，但没有会话，会话变量用默认值。"""
    _scripted(monkeypatch)
    answer = "{{#conv.topic#}}|{{#start.query#}}|{{#sys.conversation_id#}}"
    hr = graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start"},
            {"id": "ans", "type": "answer", "config": {"text": answer}},
        ],
        [("start", "ans")],
        conversation=[{"name": "topic", "type": "string", "default": {"value": "无"}}],
    )
    target, target_version = await env.publish(hr, name="人事助手")
    caller = graph_of(
        AgentKind.TASK,
        [
            {"id": "start", "type": "start", "config": {"inputs": [TOPIC_INPUT]}},
            {
                "id": "sub",
                "type": "subflow",
                "config": {
                    "agent_id": str(target.id),
                    "inputs": {"query": {"ref": ["start", "topic"]}},
                    "output_fields": [{"name": "text", "type": "string"}],
                },
            },
            {
                "id": "end",
                "type": "end",
                "config": {"outputs": [{"name": "result", "value": {"ref": ["sub", "text"]}}]},
            },
        ],
        [("start", "sub"), ("sub", "end")],
    )
    caller_agent, caller_version = await env.publish(
        caller, subflows={"sub": str(target_version.id)}
    )
    run_id = await env.formal(caller_agent, caller_version, topic="年假")
    await engine.start(run_id, env.deps)

    parent = await env.run(run_id)
    assert (parent.status, parent.outputs) == (RunStatus.SUCCEEDED.value, {"result": "无|年假|"})
    (child,) = await env.children(run_id)
    assert (child.kind, child.debug, child.agent_version_id) == ("chat", False, target_version.id)
    assert (child.conversation_id, child.message_id, child.answer) == (None, None, "无|年假|")
    assert child.inputs == {"query": "年假", "files": []}
    assert "snapshot" not in child.state


# ---------------------------------------------------------------- 取消与截止时间


async def _child_started(env: Env, parent_id: uuid.UUID, started: asyncio.Event) -> RunTable:
    await asyncio.wait_for(started.wait(), WAIT_SECONDS)
    (child,) = await env.children(parent_id)
    return child


async def test_cancelling_the_parent_cancels_the_child(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    _scripted(monkeypatch, wait=blocking_script(started))
    target, target_version = await env.publish(
        _report_graph(middle=[{"id": "wait", "type": "llm"}])
    )
    caller, caller_version = await env.publish(
        _task_caller(str(target.id)), subflows={"sub": str(target_version.id)}
    )
    run_id = await env.formal(caller, caller_version, topic="三月")
    task = asyncio.create_task(engine.start(run_id, env.deps))
    child = await _child_started(env, run_id, started)
    await engine.cancel(run_id, env.deps)
    await asyncio.wait_for(task, WAIT_SECONDS)

    assert (await env.run(run_id)).status == RunStatus.CANCELLED.value
    child = await env.run(child.id)
    assert child.status == RunStatus.CANCELLED.value
    assert (await env.steps(child.id))["wait"].status == "cancelled"
    name, data = (await env.events(child.id))[-1]
    assert (name, data["status"]) == ("run.end", "cancelled")


async def test_the_child_deadline_follows_the_parent(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    _scripted(monkeypatch, wait=blocking_script(started))
    target, target_version = await env.publish(
        _report_graph(middle=[{"id": "wait", "type": "llm"}])
    )
    short = TEST_LIMITS.model_copy(update={"timeout_seconds": 1})
    caller, caller_version = await env.publish(
        _task_caller(str(target.id)), subflows={"sub": str(target_version.id)}, limits=short
    )
    run_id = await env.formal(caller, caller_version, topic="三月")
    await asyncio.wait_for(engine.start(run_id, env.deps), WAIT_SECONDS)

    parent = await env.run(run_id)
    assert (parent.status, parent.error_code) == ("failed", "RUN_TIMEOUT")
    (child,) = await env.children(run_id)
    # 子运行自己能跑 300 秒，跟着父运行剩下的时间结束：超时，或者随父节点一起被取消
    assert child.status in {RunStatus.FAILED.value, RunStatus.CANCELLED.value}
    if child.status == RunStatus.FAILED.value:
        assert child.error_code == "RUN_TIMEOUT"


# ---------------------------------------------------------------- 调用链


async def test_the_call_chain_stops_after_two_levels(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scripted(monkeypatch)
    # c 再往下调一层（目标是谁都无所谓：深度先拦住）
    c_agent, c_version = await env.publish(
        _task_caller(str(uuid.uuid4())), name="c", subflows={"sub": str(uuid.uuid4())}
    )
    b_agent, b_version = await env.publish(
        _task_caller(str(c_agent.id)), name="b", subflows={"sub": str(c_version.id)}
    )
    a_agent, a_version = await env.publish(
        _task_caller(str(b_agent.id)), name="a", subflows={"sub": str(b_version.id)}
    )
    run_id = await env.formal(a_agent, a_version, topic="三月")
    await engine.start(run_id, env.deps)

    (b_run,) = await env.children(run_id)
    (c_run,) = await env.children(b_run.id)
    assert await env.children(c_run.id) == []
    assert (b_run.agent_id, c_run.agent_id) == (b_agent.id, c_agent.id)
    assert (c_run.status, c_run.error_message) == ("failed", "子流程的调用链超过 2 层")
    assert b_run.error_message == "子运行失败（SUBFLOW_FAILED）：子流程的调用链超过 2 层"
    parent = await env.run(run_id)
    assert (parent.status, parent.error_code) == ("failed", "SUBFLOW_FAILED")


# ---------------------------------------------------------------- 智能体工具


def _agent_caller(agent_id: str) -> Graph:
    return graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start"},
            {
                "id": "agent",
                "type": "agent",
                "config": {
                    "model": {"model_or_route": "route_main"},
                    "query": "{{#start.query#}}",
                    "agent_tools": [{"agent_id": agent_id, "name": "write_report"}],
                },
            },
            {"id": "ans", "type": "answer", "config": {"text": "{{#agent.text#}}"}},
        ],
        [("start", "agent"), ("agent", "ans")],
    )


async def test_an_agent_tool_runs_a_child(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    _scripted(monkeypatch)
    target, target_version = await env.publish(_report_graph(), name="周报生成")
    call = ToolCallPart(id="c1", name="write_report", arguments_json='{"topic": "三月"}')
    replies = [
        routed_response("", tool_calls=(call,), finish_reason="tool_calls", tokens_in=10),
        routed_response("周报好了", tokens_in=20, tokens_out=4),
    ]

    def reply(request: ChatRequest) -> ChatResponse:
        return replies.pop(0)

    hub = FakeModelHub(chat_handler=reply)
    deps = replace(env.deps, model_hub=hub)
    run_id = await env.debug(
        _agent_caller(str(target.id)),
        subflows={f"agent/{target.id}": str(target_version.id)},
        query="写周报",
    )
    await engine.start(run_id, deps)

    parent = await env.run(run_id)
    assert (parent.status, parent.answer) == (RunStatus.SUCCEEDED.value, "周报好了")
    (child,) = await env.children(run_id)
    assert (child.status, child.outputs) == (RunStatus.SUCCEEDED.value, {"report": "报告：三月"})

    events = {name: data for name, data in await env.events(run_id) if name.startswith("tool.")}
    assert events["tool.call"]["agent_id"] == str(target.id)
    assert events["tool.call"].get("binding_id") is None
    assert events["tool.result"]["child_run_id"] == str(child.id)
    detail = (await env.steps(run_id))["agent"].detail
    assert detail is not None
    (record,) = detail["tool_calls"]
    assert (record["agent_id"], record["child_run_id"]) == (str(target.id), str(child.id))
    # 结果交回模型：任务型是输出的 JSON
    (_first, second) = hub.chat_calls
    (part,) = second.messages[-1].parts
    assert isinstance(part, ToolResultPart)
    assert '{"report":"报告：三月"}' in part.content
