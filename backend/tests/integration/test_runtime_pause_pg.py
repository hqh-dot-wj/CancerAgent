"""暂停、处理待处理项与恢复的端到端（docs/design/agent-v1.md 第 5.3、14.7 节）：
PostgreSQL + 真的引擎。

- 对话型：人工输入让运行暂停，库里先存好现场再发 human_input.required；详情只给待处理项，
  不给恢复用的现场；提交不合法 400（带 field），合法的提交后在 api 进程里恢复、跑到 run.end，
  恢复后第一条事件是同一个 step_id 的 node.start；
- 任务型：工具确认逐项处理，能看到运行的别人 403；全部处理完投递到 worker，
  由 engine.start 接着跑完；步骤的用量和详情按恢复后的覆盖；
- 取消暂停中的运行：步骤、待处理项一并结束，之后再提交 409 RUN_ALREADY_ENDED；
- 巡检：到期的暂停运行（SKIP LOCKED）按超时处理后投递恢复，人工输入走 timeout 出口；
- 失联巡检：等恢复认领的 running 运行按排队的宽限期算，不按心跳超时中断。

模型类节点用 runtime_fakes 的脚本替身（替换 launcher 里的 executor_for），人工输入用真的执行器。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dsl import Graph
from app.agent.enums import AgentKind
from app.agent.tables import AgentTable
from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.core.locking import DistributedLockManager
from app.iam.permissions import Level
from app.iam.ports import UserRecord
from app.runtime import engine as engine_module
from app.runtime import repo, tasks
from app.runtime.deps import EXECUTE_RUN_TASK
from app.runtime.engine import launcher as launcher_module
from app.runtime.engine.context import StepUsage
from app.runtime.enums import RunStatus, StepStatus
from app.runtime.router import RUNTIME_API_PREFIX
from app.runtime.tables import RunStepTable, RunTable
from tests.helpers.agent_seed import seed_agent, seed_run
from tests.helpers.knowledge_app import create_user
from tests.helpers.knowledge_fakes import RecordingTaskQueue
from tests.helpers.runtime_app import RuntimeTestApp, build_runtime_app, grant_agent
from tests.helpers.runtime_fakes import (
    PausingExecutor,
    confirm_script,
    decided_script,
    graph_of,
    pause_lookup,
)

pytestmark = pytest.mark.integration

START = {"id": "start", "type": "start"}


@pytest.fixture
async def rapp(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> AsyncIterator[RuntimeTestApp]:
    harness = build_runtime_app(pg_session_factory, settings=test_settings, engine=engine_module)
    try:
        yield harness
    finally:
        await harness.aclose()


def _review_graph() -> Graph:
    """对话型：人工输入以后回复点的按钮和意见；超时也接到回复。"""
    review = {
        "id": "hi",
        "type": "human_input",
        "config": {
            "title": "审批",
            "content": "请审批：{{#start.query#}}",
            "fields": [
                {
                    "name": "comment",
                    "type": "string",
                    "label": "意见",
                    "default": {"value": "同意"},
                },
                {"name": "score", "type": "number", "label": "评分", "required": True},
            ],
            "actions": [{"id": "approve", "label": "通过"}, {"id": "reject", "label": "驳回"}],
            "timeout_minutes": 30,
        },
    }
    answer = {
        "id": "ans",
        "type": "answer",
        "config": {"text": "{{#hi.action#}}：{{#hi.comment#}}"},
    }
    return graph_of(
        AgentKind.CHAT,
        [START, review, answer],
        [
            ("start", "hi"),
            ("hi", "approve", "ans"),
            ("hi", "reject", "ans"),
            ("hi", "timeout", "ans"),
        ],
    )


def _confirm_graph() -> Graph:
    end = {
        "id": "end",
        "type": "end",
        "config": {"outputs": [{"name": "summary", "value": {"ref": ["ask", "text"]}}]},
    }
    return graph_of(
        AgentKind.TASK,
        [START, {"id": "ask", "type": "llm"}, end],
        [("start", "ask"), ("ask", "end")],
    )


async def _agent(rapp: RuntimeTestApp, owner: UserRecord, graph: Graph) -> AgentTable:
    async with rapp.factory() as session:
        agent = await seed_agent(session, owner_id=owner.id, kind=graph.kind, graph=graph)
        await session.commit()
    return agent


async def _queue(
    rapp: RuntimeTestApp, agent: AgentTable, owner: UserRecord, **extra: Any
) -> uuid.UUID:
    async with rapp.factory() as session:
        run = await seed_run(session, agent, created_by=owner.id, **extra)
        await session.commit()
    return run.id


async def _run(rapp: RuntimeTestApp, run_id: uuid.UUID) -> RunTable:
    async with rapp.factory() as session:
        row = await session.get(RunTable, run_id)
        assert row is not None
        return row


async def _steps(rapp: RuntimeTestApp, run_id: uuid.UUID) -> dict[str, RunStepTable]:
    async with rapp.factory() as session:
        stmt = select(RunStepTable).where(RunStepTable.run_id == run_id)
        rows = (await session.execute(stmt)).scalars().all()
    return {row.node_id: row for row in rows}


async def _events(rapp: RuntimeTestApp, run_id: uuid.UUID) -> list[tuple[str, dict[str, Any]]]:
    rows = await rapp.events.read(str(run_id), count=10_000)
    return [(row.event_type, row.data) for row in rows]


def _url(run_id: uuid.UUID, suffix: str = "") -> str:
    return f"{RUNTIME_API_PREFIX}/runs/{run_id}{suffix}"


def _watch_publish(
    rapp: RuntimeTestApp, monkeypatch: pytest.MonkeyPatch, names: frozenset[str]
) -> list[tuple[str, str, list[str]]]:
    """这几种事件发出的那一刻，库里运行的状态和待处理项：用来确认先落库、后发事件。"""
    seen: list[tuple[str, str, list[str]]] = []
    original = rapp.events.publish

    async def publish(run_id: str, event_type: str, data: dict[str, Any]) -> str:
        if event_type in names:
            row = await _run(rapp, uuid.UUID(run_id))
            pending = [item["item_id"] for item in row.state.get("pending") or []]
            seen.append((event_type, row.status, pending))
        return await original(run_id, event_type, data)

    monkeypatch.setattr(rapp.events, "publish", publish)
    return seen


def _after(events: list[tuple[str, dict[str, Any]]], name: str) -> list[tuple[str, dict[str, Any]]]:
    """最后一条 name 事件之后的事件。"""
    names = [event for event, _data in events]
    last = len(names) - 1 - names[::-1].index(name)
    return events[last + 1 :]


# ---------------------------------------------------------------- 对话型：人工输入


async def test_chat_run_pauses_for_input_and_resumes_after_submission(
    rapp: RuntimeTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await create_user(rapp.factory, "owner")
    agent = await _agent(rapp, owner, _review_graph())
    run_id = await _queue(rapp, agent, owner, inputs={"query": "差旅报销"})
    seen = _watch_publish(rapp, monkeypatch, frozenset({"human_input.required"}))
    await rapp.runtime.launch(run_id, AgentKind.CHAT)
    await rapp.settle()

    run = await _run(rapp, run_id)
    assert run.status == RunStatus.PAUSED.value
    (item,) = run.state["pending"]
    assert item["form"]["content"] == "请审批：差旅报销"
    assert run.pending_deadline_at == datetime.fromisoformat(item["deadline_at"])
    assert [node["node_id"] for node in run.state["paused"]["nodes"]] == ["hi"]
    # 待处理项事件发出时，库里已经是 paused、待处理项已经存好
    assert seen == [("human_input.required", "paused", [item["item_id"]])]
    events = await _events(rapp, run_id)
    assert events[-1] == ("human_input.required", item)
    step = (await _steps(rapp, run_id))["hi"]
    assert (step.status, step.ended_at) == (StepStatus.PAUSED.value, None)
    assert item["step_id"] == str(step.id)

    client = await rapp.login(owner)
    detail = await client.get(_url(run_id))
    assert detail.json()["status"] == "paused"
    assert [entry["item_id"] for entry in detail.json()["pending"]] == [item["item_id"]]
    assert "resume_data" not in detail.text
    steps = (await client.get(_url(run_id, "/steps"))).json()
    assert {entry["node_id"]: entry["status"] for entry in steps}["hi"] == "paused"

    body = {"item_id": item["item_id"], "action_id": "approve", "values": {"score": "高"}}
    bad = await client.post(_url(run_id, "/human-inputs"), json=body)
    assert bad.status_code == HTTPStatus.BAD_REQUEST
    assert (bad.json()["code"], bad.json()["field"]) == ("HUMAN_INPUT_INVALID", "score")

    body["values"] = {"score": 5}
    done = await client.post(_url(run_id, "/human-inputs"), json=body)
    assert done.status_code == HTTPStatus.OK, done.text
    assert done.json() == {"pending": []}
    await rapp.settle()

    run = await _run(rapp, run_id)
    assert run.status == RunStatus.SUCCEEDED.value
    assert run.answer == "approve：同意"
    assert (run.state["pending"], run.state["paused"], run.pending_deadline_at) == ([], None, None)
    step = (await _steps(rapp, run_id))["hi"]
    assert step.status == StepStatus.SUCCEEDED.value
    assert step.output == {"comment": "同意", "score": 5, "action": "approve"}
    resumed = _after(await _events(rapp, run_id), "human_input.required")
    # 恢复后的第一条事件：同一个 step_id 再发一次 node.start；最后是 run.end
    assert resumed[0][0] == "node.start"
    assert (resumed[0][1]["node_id"], resumed[0][1]["step_id"]) == ("hi", str(step.id))
    assert resumed[-1][0] == "run.end"
    assert "run.start" not in [name for name, _data in resumed]

    async with rapp.factory() as session:
        stmt = select(AuditLogTable).where(AuditLogTable.action == "runtime.human_input")
        (audit,) = (await session.execute(stmt)).scalars().all()
    assert audit.summary == {"run_id": str(run_id), "node_id": "hi", "action": "approve"}
    assert (audit.actor_id, audit.resource_id) == (owner.id, str(agent.id))


# ---------------------------------------------------------------- 任务型：工具确认


async def test_task_run_confirmations_resume_in_the_worker(
    rapp: RuntimeTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = PausingExecutor(
        {
            "ask": confirm_script(
                "create", "update", usage=StepUsage(10, 5), detail={"calls": "pending"}
            )
        },
        {"ask": decided_script(usage=StepUsage(30, 12), detail={"calls": "done"})},
    )
    monkeypatch.setattr(launcher_module, "executor_for", pause_lookup(fake))
    owner = await create_user(rapp.factory, "owner")
    auditor = await create_user(rapp.factory, "auditor")
    stranger = await create_user(rapp.factory, "stranger")
    agent = await _agent(rapp, owner, _confirm_graph())
    await grant_agent(rapp.factory, agent.id, auditor, Level.MANAGE)
    run_id = await _queue(rapp, agent, owner)
    seen = _watch_publish(rapp, monkeypatch, frozenset({"tool.confirm_required"}))
    await engine_module.start(run_id, rapp.runtime.deps)

    run = await _run(rapp, run_id)
    assert run.status == RunStatus.PAUSED.value
    create, update_item = run.state["pending"]
    ids = [create["item_id"], update_item["item_id"]]
    assert seen == [("tool.confirm_required", "paused", ids)] * 2
    step = (await _steps(rapp, run_id))["ask"]
    assert (step.status, step.detail) == (StepStatus.PAUSED.value, {"calls": "pending"})
    assert (step.usage or {})["input_tokens"] == 10

    decide = {"decisions": [{"item_id": update_item["item_id"], "approved": False}]}
    other = await rapp.login(auditor)
    denied = await other.post(_url(run_id, "/confirmations"), json=decide)
    assert (denied.status_code, denied.json()["code"]) == (
        HTTPStatus.FORBIDDEN,
        "PERMISSION_DENIED",
    )
    hidden = await (await rapp.login(stranger)).post(_url(run_id, "/confirmations"), json=decide)
    assert (hidden.status_code, hidden.json()["code"]) == (HTTPStatus.NOT_FOUND, "RUN_NOT_FOUND")

    client = await rapp.login(owner)
    first = await client.post(_url(run_id, "/confirmations"), json=decide)
    assert first.status_code == HTTPStatus.OK, first.text
    assert [entry["item_id"] for entry in first.json()["pending"]] == [create["item_id"]]
    assert (await _run(rapp, run_id)).pending_deadline_at == datetime.fromisoformat(
        create["deadline_at"]
    )
    again = await client.post(_url(run_id, "/confirmations"), json=decide)
    assert (again.status_code, again.json()["code"]) == (
        HTTPStatus.CONFLICT,
        "PENDING_ITEM_NOT_FOUND",
    )
    rapp.queue.take()

    last = {"decisions": [{"item_id": create["item_id"], "approved": True}]}
    done = await client.post(_url(run_id, "/confirmations"), json=last)
    assert done.json() == {"pending": []}
    run = await _run(rapp, run_id)
    assert (run.status, run.heartbeat_at is not None) == (RunStatus.RUNNING.value, True)
    assert [(task.name, task.args) for task in rapp.queue.take()] == [
        (EXECUTE_RUN_TASK, (str(run_id),))
    ]
    resolved = await client.post(_url(run_id, "/confirmations"), json=last)
    assert (resolved.status_code, resolved.json()["code"]) == (
        HTTPStatus.CONFLICT,
        "RUN_NOT_PAUSED",
    )

    await engine_module.start(run_id, rapp.runtime.deps)  # worker 里的 execute_run
    run = await _run(rapp, run_id)
    assert run.status == RunStatus.SUCCEEDED.value
    assert run.outputs == {"summary": "approved,rejected"}
    ((_node, resumed),) = fake.resumed
    assert [item.item_id for item in resumed.resolutions] == ids
    step = (await _steps(rapp, run_id))["ask"]
    assert (step.status, step.detail) == (StepStatus.SUCCEEDED.value, {"calls": "done"})
    assert ((step.usage or {})["input_tokens"], (step.usage or {})["output_tokens"]) == (30, 12)
    assert step.ended_at is not None
    events = await _events(rapp, run_id)
    starts = [
        data["step_id"]
        for name, data in events
        if name == "node.start" and data["node_id"] == "ask"
    ]
    assert starts == [str(step.id)] * 2
    assert events[-1][0] == "run.end"


# ---------------------------------------------------------------- 取消


async def test_cancelling_a_paused_run_closes_everything(rapp: RuntimeTestApp) -> None:
    owner = await create_user(rapp.factory, "owner")
    agent = await _agent(rapp, owner, _review_graph())
    run_id = await _queue(rapp, agent, owner, inputs={"query": "差旅报销"})
    await rapp.runtime.launch(run_id, AgentKind.CHAT)
    await rapp.settle()
    (item,) = (await _run(rapp, run_id)).state["pending"]

    client = await rapp.login(owner)
    cancelled = await client.post(_url(run_id, "/cancel"))
    assert cancelled.status_code == HTTPStatus.ACCEPTED
    run = await _run(rapp, run_id)
    assert run.status == RunStatus.CANCELLED.value
    assert (run.state["pending"], run.state["paused"], run.pending_deadline_at) == ([], None, None)
    assert run.ended_at is not None
    step = (await _steps(rapp, run_id))["hi"]
    assert step.status == StepStatus.CANCELLED.value
    assert step.ended_at is not None
    name, data = (await _events(rapp, run_id))[-1]
    assert (name, data["status"]) == ("run.end", "cancelled")

    body = {"item_id": item["item_id"], "action_id": "approve", "values": {"score": 1}}
    late = await client.post(_url(run_id, "/human-inputs"), json=body)
    assert (late.status_code, late.json()["code"]) == (HTTPStatus.CONFLICT, "RUN_ALREADY_ENDED")


# ---------------------------------------------------------------- 巡检


async def _expire_now(rapp: RuntimeTestApp, run_id: uuid.UUID) -> None:
    """把待处理项的截止时间挪到一分钟前。"""
    past = datetime.now(tz=UTC) - timedelta(minutes=1)
    row = await _run(rapp, run_id)
    items = [{**item, "deadline_at": past.isoformat()} for item in row.state["pending"]]
    async with rapp.factory() as session:
        stmt = (
            update(RunTable)
            .where(RunTable.id == run_id)
            .values(state={**row.state, "pending": items}, pending_deadline_at=past)
        )
        await session.execute(stmt)
        await session.commit()


async def test_sweeper_times_out_due_items_and_resumes_in_the_worker(rapp: RuntimeTestApp) -> None:
    owner = await create_user(rapp.factory, "owner")
    agent = await _agent(rapp, owner, _review_graph())
    due_id = await _queue(rapp, agent, owner, inputs={"query": "到期"})
    later_id = await _queue(rapp, agent, owner, inputs={"query": "没到期"})
    for run_id in (due_id, later_id):
        await rapp.runtime.launch(run_id, AgentKind.CHAT)
    await rapp.settle()
    await _expire_now(rapp, due_id)

    async with rapp.factory() as holder:
        assert await repo.list_due_paused_runs(holder, limit=10) == [due_id]
        # 正被别人锁着的跳过（SKIP LOCKED）
        async with rapp.factory() as other:
            assert await repo.list_due_paused_runs(other, limit=10) == []
        await holder.rollback()

    queue = RecordingTaskQueue()
    locks = DistributedLockManager(rapp.redis)
    deps = rapp.runtime.deps
    assert await tasks.expire_pending_once(deps, locks, queue) == [due_id]
    assert [(task.name, task.args) for task in queue.sent] == [
        (tasks.RESUME_RUN_TASK, (str(due_id),))
    ]
    run = await _run(rapp, due_id)
    assert run.status == RunStatus.RUNNING.value
    (resolution,) = run.state["resolutions"].values()
    assert (resolution["action_id"], resolution["timed_out"]) == ("timeout", True)
    assert (await _run(rapp, later_id)).status == RunStatus.PAUSED.value

    await tasks.resume_guarded(engine_module, deps, due_id)  # worker 里的 resume_run
    run = await _run(rapp, due_id)
    assert run.status == RunStatus.SUCCEEDED.value
    assert run.answer == "timeout：同意"
    assert (await _steps(rapp, due_id))["hi"].output == {
        "comment": "同意",
        "score": None,
        "action": "timeout",
    }
    # 再跑一次巡检：没有到期的了
    assert await tasks.expire_pending_once(deps, locks, queue) == []


async def test_reaper_gives_runs_waiting_for_resume_the_queue_grace(rapp: RuntimeTestApp) -> None:
    owner = await create_user(rapp.factory, "owner")
    agent = await _agent(rapp, owner, _review_graph())
    stale = datetime.now(tz=UTC) - timedelta(minutes=5)
    paused_scene: Mapping[str, Any] = {"paused": {"nodes": [], "remaining_ms": 1000}}
    waiting = await _queue(
        rapp, agent, owner, status=RunStatus.RUNNING, heartbeat_at=stale, state=dict(paused_scene)
    )
    lost = await _queue(rapp, agent, owner, status=RunStatus.RUNNING, heartbeat_at=stale, state={})
    deps = rapp.runtime.deps

    ended = await tasks.reap_stale_runs_once(deps.session_factory, deps.events, deps.settings)
    assert [entry.id for entry in ended] == [lost]
    assert (await _run(rapp, waiting)).status == RunStatus.RUNNING.value

    long_ago = datetime.now(tz=UTC) - timedelta(seconds=tasks.QUEUED_DEBUG_MAX_SECONDS + 60)
    async with rapp.factory() as session:
        await session.execute(
            update(RunTable).where(RunTable.id == waiting).values(heartbeat_at=long_ago)
        )
        await session.commit()
    ended = await tasks.reap_stale_runs_once(deps.session_factory, deps.events, deps.settings)
    assert [entry.id for entry in ended] == [waiting]
