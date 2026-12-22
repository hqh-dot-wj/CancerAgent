"""引擎的集成测试（docs/design/agent-v1.md 第 11.3、11.4、14.1、14.5、14.8、14.9 节）。

用真实的 PostgreSQL：

- 运行和步骤落库：状态、答复、输出、用量、state 里的变量池和会话变量，事件从 run.start 到 run.end；
- 同一运行并发开始只有一方执行（带条件的 UPDATE 认领）；
- 取消：queued 直接取消；running 由引擎看到取消标记后停下；进程退出时标为中断；
- 心跳：巡视按间隔写 heartbeat_at，运行已不是 running 时让引擎停下；
- 步骤的缓冲写入按 id 合并，NULL 和截断标记写对；
- 调试会话沿用上一轮的会话变量和历史；正式运行结束后上报没检索到的查询。

模型、检索类节点用 runtime_fakes 的脚本替身（替换 launcher 里的 executor_for）。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent.dsl import Graph, Snapshot
from app.agent.enums import AgentKind
from app.agent.tables import AgentTable
from app.core.config import Settings
from app.core.redis import RunEventStream
from app.iam.ports import NewGroup, NewUser
from app.iam.repo import SqlAlchemyIamStore
from app.runtime import engine
from app.runtime.engine import EngineDeps
from app.runtime.engine import launcher as launcher_module
from app.runtime.engine.context import NodeContext, NodeError, NodeOutcome, PlannedNode
from app.runtime.engine.runs import (
    RunEnding,
    claim_run,
    finish_run,
    load_debug_history,
    mark_interrupted,
    touch_heartbeat,
)
from app.runtime.engine.steps import StepBuffer, StepRecord
from app.runtime.engine.supervisor import Supervisor, supervising
from app.runtime.enums import RunErrorCode, RunStatus, StepStatus
from app.runtime.tables import RunStepTable, RunTable
from tests.conftest import FakeAsyncRedis
from tests.helpers.agent_seed import seed_agent, seed_run, seed_version
from tests.helpers.pg_race import race_behind
from tests.helpers.runtime_fakes import (
    ScriptedExecutor,
    UnusedModelHub,
    UnusedRetrieval,
    blocking_script,
    default_outputs,
    executor_lookup,
    graph_of,
)
from tests.helpers.toolhub_fakes import UnusedToolhub

pytestmark = pytest.mark.integration

WAIT_SECONDS = 10
START = {"id": "start", "type": "start"}
KB_ID = "0193f5c0-0000-7000-8000-00000000abcd"


async def _allow(session: AsyncSession, snapshot: Snapshot, agent_id: str) -> NodeError | None:
    return None


@dataclass
class Env:
    factory: async_sessionmaker[AsyncSession]
    engine: AsyncEngine
    redis: FakeAsyncRedis
    deps: EngineDeps
    user_id: str

    async def events(self, run_id: uuid.UUID) -> list[tuple[str, dict[str, Any]]]:
        rows = await self.deps.events.read(str(run_id), count=10_000)
        return [(row.event_type, row.data) for row in rows]

    async def names(self, run_id: uuid.UUID) -> list[str]:
        return [name for name, _data in await self.events(run_id)]

    async def run(self, run_id: uuid.UUID) -> RunTable:
        async with self.factory() as session:
            row = await session.get(RunTable, run_id)
            assert row is not None
            return row

    async def steps(self, run_id: uuid.UUID) -> dict[str, RunStepTable]:
        async with self.factory() as session:
            stmt = select(RunStepTable).where(RunStepTable.run_id == run_id)
            rows = (await session.execute(stmt)).scalars().all()
        return {row.node_id: row for row in rows}

    async def agent(self, graph: Graph) -> AgentTable:
        async with self.factory() as session:
            agent = await seed_agent(session, owner_id=self.user_id, kind=graph.kind, graph=graph)
            await session.commit()
        return agent

    async def queue(self, agent: AgentTable, **extra: Any) -> uuid.UUID:
        extra.setdefault("created_by", self.user_id)
        async with self.factory() as session:
            run = await seed_run(session, agent, **extra)
            await session.commit()
        return run.id


@pytest.fixture
async def env(
    pg_engine: AsyncEngine,
    pg_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> AsyncIterator[Env]:
    async with pg_session_factory() as session:
        store = SqlAlchemyIamStore(session)
        group = await store.create_group(NewGroup(name="研发部"))
        user = await store.create_user(
            NewUser(
                username="runner",
                display_name="运行人",
                password_hash="argon2-hash",
                must_change_password=False,
            )
        )
        await store.set_user_groups(user.id, [group.id])
        await session.commit()
    redis = FakeAsyncRedis()
    deps = EngineDeps(
        settings=test_settings,
        session_factory=pg_session_factory,
        events=RunEventStream(redis),
        model_hub=UnusedModelHub(),
        retrieval=UnusedRetrieval(),
        toolhub=UnusedToolhub(),
        access_check=_allow,
    )
    yield Env(pg_session_factory, pg_engine, redis, deps, user.id)


def _scripted(monkeypatch: pytest.MonkeyPatch, **scripts: Any) -> ScriptedExecutor:
    """模型类节点换成脚本替身，纯逻辑节点照样用真的执行器。"""
    fake = ScriptedExecutor(scripts)
    monkeypatch.setattr(launcher_module, "executor_for", executor_lookup(fake))
    return fake


def _chat_graph() -> Graph:
    """先读上一轮的会话变量，再写这一轮的：调试会话沿用的就是它。"""
    return graph_of(
        AgentKind.CHAT,
        [
            START,
            {
                "id": "t",
                "type": "template",
                "config": {
                    "template": (
                        "{{#sys.user_name#}}|{{#sys.department_names#}}|上次：{{#conv.topic#}}"
                    )
                },
            },
            {
                "id": "assign",
                "type": "variable_assigner",
                "config": {
                    "items": [
                        {"variable": "topic", "op": "set", "value": {"ref": ["start", "query"]}},
                    ]
                },
            },
            {"id": "ans", "type": "answer", "config": {"text": "{{#t.output#}}"}},
        ],
        [("start", "t"), ("t", "assign"), ("assign", "ans")],
        conversation=[{"name": "topic", "type": "string", "default": {"value": "无"}}],
    )


def _task_graph(*, reach_end: bool = True) -> Graph:
    edges: list[Any] = [("start", "check"), ("check", "yes", "t"), ("t", "end")]
    if reach_end:
        edges.append(("check", "else", "t"))
    return graph_of(
        AgentKind.TASK,
        [
            {
                "id": "start",
                "type": "start",
                "config": {"inputs": [{"name": "topic", "type": "string", "required": True}]},
            },
            {
                "id": "check",
                "type": "if_else",
                "config": {
                    "cases": [
                        {
                            "id": "yes",
                            "condition": {
                                "items": [
                                    {
                                        "left": {"ref": ["start", "topic"]},
                                        "op": "eq",
                                        "right": {"value": "走"},
                                    },
                                ]
                            },
                        }
                    ]
                },
            },
            {"id": "t", "type": "template", "config": {"template": "关于{{#start.topic#}}"}},
            {
                "id": "end",
                "type": "end",
                "config": {"outputs": [{"name": "summary", "value": {"ref": ["t", "output"]}}]},
            },
        ],
        edges,
    )


# ---------------------------------------------------------------- 跑完落库


async def test_chat_debug_run_is_persisted_with_its_steps(env: Env) -> None:
    agent = await env.agent(_chat_graph())
    run_id = await env.queue(agent, inputs={"query": "报销"})
    await engine.start(run_id, env.deps)

    run = await env.run(run_id)
    assert run.status == RunStatus.SUCCEEDED.value
    assert run.answer == '运行人|["研发部"]|上次：无'
    assert run.outputs is None
    assert run.error_code is None
    assert run.started_at is not None
    assert run.heartbeat_at is not None
    assert run.ended_at is not None
    assert run.usage["node_executions"] == 4
    assert run.usage["input_tokens"] == 0
    assert run.state["conversation"] == {"topic": "报销"}
    assert run.state["pool"]["start"]["query"] == "报销"
    assert "snapshot" in run.state
    assert "engine" in run.state

    steps = await env.steps(run_id)
    assert {node: step.status for node, step in steps.items()} == dict.fromkeys(
        ("start", "t", "assign", "ans"), StepStatus.SUCCEEDED.value
    )
    template = steps["t"]
    assert template.output == {"output": '运行人|["研发部"]|上次：无'}
    assert template.input == {
        "sys.user_name": "运行人",
        "sys.department_names": ["研发部"],
        "conv.topic": "无",
    }
    assert template.usage is None
    assert template.ended_at is not None
    assert steps["assign"].detail == {
        "assigned": [{"variable": "topic", "op": "set", "value": "报销"}]
    }
    assert steps["start"].input is None

    events = await env.events(run_id)
    names = [name for name, _data in events]
    assert names[0] == "run.start"
    assert names[-1] == "run.end"
    assert names.count("node.start") == names.count("node.end") == 4
    assert events[0][1]["debug"] is True
    end = events[-1][1]
    assert (end["status"], end["answer"]) == ("succeeded", '运行人|["研发部"]|上次：无')
    assert await env.redis.ttl(RunEventStream.stream_key(str(run_id))) > 0


async def test_debug_session_carries_conversation_and_history(env: Env) -> None:
    agent = await env.agent(_chat_graph())
    session_id = uuid.uuid4()
    first = await env.queue(agent, inputs={"query": "报销"}, debug_session_id=session_id)
    await engine.start(first, env.deps)
    second = await env.queue(agent, inputs={"query": "请假"}, debug_session_id=session_id)
    await engine.start(second, env.deps)
    assert (await env.run(second)).answer == '运行人|["研发部"]|上次：报销'

    other = await env.queue(agent, inputs={"query": "别的"})
    await engine.start(other, env.deps)
    assert (await env.run(other)).answer == '运行人|["研发部"]|上次：无'

    third = await env.queue(agent, inputs={"query": "再问"}, debug_session_id=session_id)
    claimed = await claim_run(env.factory, third)
    assert claimed is not None
    async with env.factory() as session:
        history = await load_debug_history(session, claimed)
    assert [(turn.query, turn.answer) for turn in history] == [
        ("报销", '运行人|["研发部"]|上次：无'),
        ("请假", '运行人|["研发部"]|上次：报销'),
    ]


async def test_task_run_writes_its_outputs(env: Env) -> None:
    agent = await env.agent(_task_graph())
    run_id = await env.queue(agent, inputs={"topic": "报销"})
    await engine.start(run_id, env.deps)
    run = await env.run(run_id)
    assert run.status == RunStatus.SUCCEEDED.value
    assert run.outputs == {"summary": "关于报销"}
    assert run.answer is None
    name, data = (await env.events(run_id))[-1]
    assert (name, data["status"], data["outputs"]) == (
        "run.end",
        "succeeded",
        {"summary": "关于报销"},
    )


async def test_task_that_misses_the_end_fails(env: Env) -> None:
    agent = await env.agent(_task_graph(reach_end=False))
    run_id = await env.queue(agent, inputs={"topic": "不走"})
    await engine.start(run_id, env.deps)
    run = await env.run(run_id)
    assert run.status == RunStatus.FAILED.value
    assert run.error_code == RunErrorCode.END_NOT_REACHED.value
    assert run.outputs is None
    async with env.factory() as session:
        stored = await session.scalar(
            select(RunTable.outputs.is_(None)).where(RunTable.id == run_id)
        )
    assert stored is True  # SQL NULL，不是 JSON null
    name, data = (await env.events(run_id))[-1]
    assert name == "run.error"
    assert (data["status"], data["code"], data["retryable"]) == ("failed", "END_NOT_REACHED", False)
    assert (await env.steps(run_id))["end"].status == StepStatus.SKIPPED.value


async def test_failed_access_check_fails_before_any_step(env: Env) -> None:
    async def deny(session: AsyncSession, snapshot: Snapshot, agent_id: str) -> NodeError | None:
        assert agent_id == str(agent.id)
        return NodeError(RunErrorCode.REPUBLISH_REQUIRED, "模型已下线")

    agent = await env.agent(_chat_graph())
    run_id = await env.queue(agent, inputs={"query": "报销"})
    await engine.start(run_id, replace(env.deps, access_check=deny))
    run = await env.run(run_id)
    assert run.status == RunStatus.FAILED.value
    assert (run.error_code, run.error_message) == ("REPUBLISH_REQUIRED", "模型已下线")
    assert await env.steps(run_id) == {}
    assert await env.names(run_id) == ["run.error"]


async def test_missing_initiator_fails_the_run(env: Env) -> None:
    agent = await env.agent(_chat_graph())
    run_id = await env.queue(agent, inputs={"query": "报销"}, created_by="usr_gone")
    await engine.start(run_id, env.deps)
    run = await env.run(run_id)
    assert run.status == RunStatus.FAILED.value
    assert run.error_code == RunErrorCode.INTERNAL_ERROR.value


async def test_unhandled_executor_error_is_stored_as_internal_error(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        raise RuntimeError("内部细节 secret")

    _scripted(monkeypatch, llm=boom)
    graph = graph_of(AgentKind.CHAT, [START, {"id": "llm", "type": "llm"}], [("start", "llm")])
    run_id = await env.queue(await env.agent(graph), inputs={"query": "问"})
    await engine.start(run_id, env.deps)
    run = await env.run(run_id)
    assert (run.status, run.error_code, run.error_node_id) == ("failed", "INTERNAL_ERROR", "llm")
    assert "secret" not in (run.error_message or "")
    step = (await env.steps(run_id))["llm"]
    assert (step.status, step.error_code) == ("failed", "INTERNAL_ERROR")
    assert "secret" not in str(await env.events(run_id))


# ---------------------------------------------------------------- 只执行一次


async def test_concurrent_starts_run_the_graph_once(env: Env) -> None:
    agent = await env.agent(_chat_graph())
    run_id = await env.queue(agent, inputs={"query": "报销"})

    async def lock_run(session: AsyncSession) -> None:
        await session.execute(select(RunTable.id).where(RunTable.id == run_id).with_for_update())

    calls = [claim_run(env.factory, run_id), claim_run(env.factory, run_id)]
    in_flight, claimed = await race_behind(lock_run, env.factory, env.engine, calls)
    assert in_flight == len(calls)
    assert sum(item is not None for item in claimed) == 1
    # 已被认领的运行再开始不会执行
    await engine.start(run_id, env.deps)
    assert await env.names(run_id) == []


async def test_start_twice_at_once_executes_once(env: Env) -> None:
    agent = await env.agent(_chat_graph())
    run_id = await env.queue(agent, inputs={"query": "报销"})

    async def lock_run(session: AsyncSession) -> None:
        await session.execute(select(RunTable.id).where(RunTable.id == run_id).with_for_update())

    calls = [engine.start(run_id, env.deps), engine.start(run_id, env.deps)]
    in_flight, _results = await race_behind(lock_run, env.factory, env.engine, calls)
    assert in_flight == len(calls)
    names = await env.names(run_id)
    assert names.count("run.start") == 1
    assert names.count("run.end") == 1
    assert len(await env.steps(run_id)) == 4


async def test_chat_run_created_running_is_claimed_once(env: Env) -> None:
    agent = await env.agent(_chat_graph())
    run_id = await env.queue(agent, inputs={"query": "报销"}, status=RunStatus.RUNNING)
    await engine.start(run_id, env.deps)
    await engine.start(run_id, env.deps)
    assert (await env.run(run_id)).status == RunStatus.SUCCEEDED.value
    assert (await env.names(run_id)).count("run.start") == 1


# ---------------------------------------------------------------- 取消与中断


async def test_cancel_queued_run(env: Env) -> None:
    agent = await env.agent(_chat_graph())
    run_id = await env.queue(agent, inputs={"query": "报销"})
    await engine.cancel(run_id, env.deps)
    run = await env.run(run_id)
    assert run.status == RunStatus.CANCELLED.value
    assert run.ended_at is not None
    assert await env.deps.events.is_cancelled(str(run_id))
    name, data = (await env.events(run_id))[-1]
    assert (name, data["status"]) == ("run.end", "cancelled")
    await engine.start(run_id, env.deps)
    assert await env.names(run_id) == ["run.end"]


async def _start_blocked(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> tuple[uuid.UUID, asyncio.Task[None]]:
    started = asyncio.Event()
    _scripted(monkeypatch, llm=blocking_script(started))
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            {"id": "llm", "type": "llm"},
            {"id": "ans", "type": "answer", "config": {"text": "{{#llm.text#}}"}},
        ],
        [("start", "llm"), ("llm", "ans")],
    )
    run_id = await env.queue(await env.agent(graph), inputs={"query": "问"})
    task = asyncio.create_task(engine.start(run_id, env.deps))
    await asyncio.wait_for(started.wait(), WAIT_SECONDS)
    return run_id, task


async def test_cancel_running_run(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    run_id, task = await _start_blocked(env, monkeypatch)
    await engine.cancel(run_id, env.deps)
    await asyncio.wait_for(task, WAIT_SECONDS)
    run = await env.run(run_id)
    assert run.status == RunStatus.CANCELLED.value
    steps = await env.steps(run_id)
    assert steps["llm"].status == StepStatus.CANCELLED.value
    assert steps["llm"].ended_at is not None
    name, data = (await env.events(run_id))[-1]
    assert (name, data["status"]) == ("run.end", "cancelled")


async def test_process_exit_marks_the_run_interrupted(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, task = await _start_blocked(env, monkeypatch)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    run = await env.run(run_id)
    assert (run.status, run.error_code) == ("interrupted", "INTERRUPTED")
    assert (await env.steps(run_id))["llm"].status != StepStatus.RUNNING.value
    name, data = (await env.events(run_id))[-1]
    assert (name, data["status"], data["retryable"]) == ("run.error", "interrupted", True)


async def test_finish_and_interrupt_only_apply_to_running_runs(env: Env) -> None:
    agent = await env.agent(_chat_graph())
    queued = await env.queue(agent)
    ending = RunEnding(status=RunStatus.SUCCEEDED, usage={}, state={})
    assert not await finish_run(env.factory, queued, ending)
    running = await env.queue(agent, status=RunStatus.RUNNING)
    buffer = StepBuffer(env.factory, max_io_bytes=1024)
    buffer.put(_step(running, "llm", StepStatus.RUNNING))
    await buffer.flush()
    assert await mark_interrupted(env.factory, running)
    assert not await mark_interrupted(env.factory, running)
    step = (await env.steps(running))["llm"]
    assert (step.status, step.error_code) == ("failed", "INTERRUPTED")
    assert (await env.run(running)).status == RunStatus.INTERRUPTED.value


# ---------------------------------------------------------------- 心跳与巡视


class Control:
    def __init__(self) -> None:
        self.cancelled = 0
        self.interrupted: list[NodeError] = []

    def cancel(self) -> None:
        self.cancelled += 1

    def interrupt(self, error: NodeError) -> None:
        self.interrupted.append(error)


async def _old_heartbeat_run(env: Env) -> uuid.UUID:
    agent = await env.agent(_chat_graph())
    old = datetime.now(tz=UTC) - timedelta(hours=1)
    return await env.queue(agent, status=RunStatus.RUNNING, heartbeat_at=old)


async def test_touch_heartbeat_moves_it_forward(env: Env) -> None:
    run_id = await _old_heartbeat_run(env)
    before = (await env.run(run_id)).heartbeat_at
    assert await touch_heartbeat(env.factory, run_id)
    after = (await env.run(run_id)).heartbeat_at
    assert before is not None and after is not None
    assert after - before > timedelta(minutes=59)
    queued = await env.queue(await env.agent(_chat_graph()))
    assert not await touch_heartbeat(env.factory, queued)


def _supervisor(
    env: Env, run_id: uuid.UUID, control: Control, seconds: float, steps: StepBuffer | None = None
) -> Supervisor:
    return Supervisor(
        run_id=run_id,
        events=env.deps.events,
        steps=steps or StepBuffer(env.factory, max_io_bytes=1024),
        session_factory=env.factory,
        heartbeat_seconds=seconds,
        control=control,
    )


async def test_supervisor_writes_heartbeats_and_steps(env: Env) -> None:
    run_id = await _old_heartbeat_run(env)
    before = (await env.run(run_id)).heartbeat_at
    control = Control()
    steps = StepBuffer(env.factory, max_io_bytes=1024)
    steps.put(_step(run_id, "llm", StepStatus.RUNNING))
    supervisor = _supervisor(env, run_id, control, 0.1, steps)
    async with supervising(supervisor):
        for _ in range(int(WAIT_SECONDS / 0.1)):
            await asyncio.sleep(0.1)
            if (await env.run(run_id)).heartbeat_at != before and await env.steps(run_id):
                break
    assert (await env.run(run_id)).heartbeat_at != before
    assert "llm" in await env.steps(run_id)
    assert control.cancelled == 0
    assert control.interrupted == []


async def test_supervisor_reacts_to_cancel_and_lost_runs(env: Env) -> None:
    run_id = await _old_heartbeat_run(env)
    control = Control()
    supervisor = _supervisor(env, run_id, control, 10)
    await supervisor.poll_cancel()
    assert control.cancelled == 0
    await env.deps.events.request_cancel(str(run_id))
    await supervisor.poll_cancel()
    await supervisor.poll_cancel()
    assert control.cancelled == 1
    await supervisor.beat()
    assert control.interrupted == []
    assert await mark_interrupted(env.factory, run_id)
    await supervisor.beat()
    assert [error.code for error in control.interrupted] == [RunErrorCode.INTERRUPTED]


# ---------------------------------------------------------------- 步骤的缓冲写入


def _step(run_id: uuid.UUID, node_id: str, status: StepStatus, **extra: Any) -> StepRecord:
    return StepRecord(
        id=extra.pop("id", uuid.uuid4()),
        run_id=run_id,
        node_id=node_id,
        node_type="llm",
        status=status,
        started_at=datetime.now(tz=UTC),
        **extra,
    )


async def test_step_buffer_merges_by_id_and_writes_nulls(env: Env) -> None:
    run_id = await env.queue(await env.agent(_chat_graph()), status=RunStatus.RUNNING)
    buffer = StepBuffer(env.factory, max_io_bytes=64)
    first = _step(run_id, "a", StepStatus.RUNNING)
    buffer.put(first)
    buffer.put(_step(run_id, "b", StepStatus.RUNNING, input={"start.query": "问"}))
    assert buffer.pending == 2
    await buffer.flush()
    assert buffer.pending == 0
    stored = await env.steps(run_id)
    assert stored["a"].input is None
    assert stored["b"].input == {"start.query": "问"}
    async with env.factory() as session:
        nulls = await session.scalar(
            select(RunStepTable.input.is_(None)).where(RunStepTable.id == first.id)
        )
    assert nulls is True

    done = replace(
        first,
        status=StepStatus.SUCCEEDED,
        output={"text": "长" * 100},
        ended_at=datetime.now(tz=UTC),
    )
    buffer.put(replace(first, status=StepStatus.RUNNING))
    buffer.put(done)
    await buffer.flush()
    stored = await env.steps(run_id)
    assert len(stored) == 2
    assert stored["a"].status == StepStatus.SUCCEEDED.value
    assert stored["a"].ended_at is not None
    assert stored["a"].output is not None
    assert stored["a"].output["_truncated"] is True


async def test_step_buffer_keeps_rows_when_the_write_fails(env: Env) -> None:
    buffer = StepBuffer(env.factory, max_io_bytes=64)
    buffer.put(_step(uuid.uuid4(), "orphan", StepStatus.RUNNING))  # 运行不存在：外键失败
    with pytest.raises(IntegrityError):
        await buffer.flush()
    assert buffer.pending == 1


# ---------------------------------------------------------------- 正式运行：未命中查询的上报


async def test_formal_run_reports_missed_queries(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    async def miss(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        ctx.report_missed_query((KB_ID, "not-a-uuid"), "没找到")
        ctx.report_missed_query((KB_ID, "not-a-uuid"), "没找到")
        return NodeOutcome(status="succeeded", outputs=default_outputs(node))

    reported: list[tuple[Sequence[uuid.UUID], str]] = []

    async def record(session: AsyncSession, *, kb_ids: Sequence[uuid.UUID], query: str) -> None:
        reported.append((kb_ids, query))

    _scripted(monkeypatch, llm=miss)
    monkeypatch.setattr(launcher_module, "report_missed_query", record)
    graph = graph_of(
        AgentKind.TASK,
        [
            START,
            {"id": "llm", "type": "llm"},
            {
                "id": "end",
                "type": "end",
                "config": {"outputs": [{"name": "text", "value": {"ref": ["llm", "text"]}}]},
            },
        ],
        [("start", "llm"), ("llm", "end")],
    )
    agent = await env.agent(graph)
    async with env.factory() as session:
        version = await seed_version(session, agent)
        await session.commit()
    run_id = await env.queue(agent, version=version)
    await engine.start(run_id, env.deps)
    run = await env.run(run_id)
    assert run.status == RunStatus.SUCCEEDED.value
    assert run.outputs == {"text": "llm.text"}
    assert reported == [([uuid.UUID(KB_ID)], "没找到")]
    start_event = (await env.events(run_id))[0][1]
    assert (start_event["debug"], start_event["agent_version_id"]) == (False, str(version.id))

    reported.clear()
    debug_run = await env.queue(agent)
    await engine.start(debug_run, env.deps)
    assert reported == []


# ---------------------------------------------------------------- 容器与错误策略（M2.4）


def _iteration_graph() -> Graph:
    return graph_of(
        AgentKind.TASK,
        [
            {
                "id": "start",
                "type": "start",
                "config": {"inputs": [{"name": "items", "type": "array[string]"}]},
            },
            {
                "id": "iter",
                "type": "iteration",
                "config": {
                    "items": {"ref": ["start", "items"]},
                    "output": {"ref": ["inner", "output"]},
                    "parallelism": 2,
                },
            },
            {
                "id": "inner",
                "type": "template",
                "parent_id": "iter",
                "config": {"template": "答：{{#iter.item#}}"},
            },
            {
                "id": "end",
                "type": "end",
                "config": {"outputs": [{"name": "result", "value": {"ref": ["iter", "output"]}}]},
            },
        ],
        [("start", "iter"), ("iter", "body", "inner"), ("iter", "out", "end")],
    )


async def _step_rows(env: Env, run_id: uuid.UUID) -> list[RunStepTable]:
    async with env.factory() as session:
        stmt = select(RunStepTable).where(RunStepTable.run_id == run_id)
        return list((await session.execute(stmt)).scalars().all())


async def test_rounds_are_persisted_under_the_container_step(env: Env) -> None:
    agent = await env.agent(_iteration_graph())
    run_id = await env.queue(agent, inputs={"items": ["a", "b", "c"]})
    await engine.start(run_id, env.deps)

    run = await env.run(run_id)
    assert run.status == RunStatus.SUCCEEDED.value
    assert run.outputs == {"result": ["答：a", "答：b", "答：c"]}
    assert run.usage["node_executions"] == 6
    # 内部节点的输出只在那一轮里，不进 run.state 的变量池
    assert "inner" not in run.state["pool"]
    rows = await _step_rows(env, run_id)
    container = next(row for row in rows if row.node_id == "iter")
    assert container.parent_step_id is None
    assert container.output == {"output": ["答：a", "答：b", "答：c"]}
    inner = sorted(
        (row for row in rows if row.node_id == "inner"), key=lambda row: row.iteration_index or 0
    )
    assert [(row.parent_step_id, row.iteration_index, row.attempt) for row in inner] == [
        (container.id, 0, 1),
        (container.id, 1, 1),
        (container.id, 2, 1),
    ]
    assert [row.output for row in inner] == [{"output": f"答：{item}"} for item in "abc"]
    starts = [data for name, data in await env.events(run_id) if name == "node.start"]
    totals = {data["iteration_total"] for data in starts if data["node_id"] == "inner"}
    assert totals == {3}


async def test_retried_and_defaulted_steps_are_persisted(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    tries: list[int] = []

    async def flaky(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        tries.append(ctx.attempt)
        return NodeOutcome(status="failed", error=NodeError(RunErrorCode.NODE_TIMEOUT, "模型超时"))

    _scripted(monkeypatch, llm=flaky)
    graph = graph_of(
        AgentKind.TASK,
        [
            START,
            {
                "id": "llm",
                "type": "llm",
                "error_policy": {
                    "retry": {"max_retries": 1, "interval_ms": 0},
                    "on_error": "default",
                    "default_output": {"text": "兜底"},
                },
            },
            {
                "id": "end",
                "type": "end",
                "config": {"outputs": [{"name": "text", "value": {"ref": ["llm", "text"]}}]},
            },
        ],
        [("start", "llm"), ("llm", "end")],
    )
    agent = await env.agent(graph)
    run_id = await env.queue(agent)
    await engine.start(run_id, env.deps)

    run = await env.run(run_id)
    assert run.status == RunStatus.SUCCEEDED.value
    assert run.outputs == {"text": "兜底"}
    assert tries == [1, 2]
    step = (await env.steps(run_id))["llm"]
    assert (step.status, step.attempt) == (StepStatus.FAILED.value, 2)
    assert (step.error_code, step.error_message) == ("NODE_TIMEOUT", "模型超时")
    assert step.output == {"text": "兜底"}
    assert step.detail == {"error_handling": "default"}
