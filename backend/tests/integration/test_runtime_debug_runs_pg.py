"""调试运行端到端（docs/design/agent-v1.md 第 8、17 节），PostgreSQL + 替身引擎。

临时快照由 A2 真实的 compile_debug_snapshot 编译（模型描述用 FakeTargets）；引擎是
tests/helpers/runtime_app.py 的 FakeEngine：认领、复查、发 run.start、delta、run.end。

- 新建 202，运行跑完以后详情、事件流、历史列表都对得上；同一调试会话可以沿用；
- draft_revision 不是最新的 412，图有问题 400 GRAPH_INVALID，输入不对 400 RUN_INPUT_INVALID
  （field 是出错的字段），调试的节点不对 400 DEBUG_NODE_INVALID，都不建运行；
  单节点试跑、从这里往下跑的端到端在 test_runtime_debug_modes_pg.py；
- 本人同时进行的调试运行到上限 429 DEBUG_RUN_LIMIT，结束一个以后又能建；
- 任务型投递到 runtime 队列，投递失败时运行直接失败；
- 取消、步骤、流过期时按库里的结果合成终态事件；列表按游标翻页。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dsl import Graph, default_graph
from app.agent.enums import AgentKind
from app.agent.tables import AgentTable
from app.core.config import Settings
from app.iam.permissions import Level, ResourceType
from app.iam.ports import UserRecord
from app.runtime.deps import EXECUTE_RUN_TASK
from app.runtime.enums import RunErrorCode, RunStatus, StepStatus
from app.runtime.router import RUNTIME_API_PREFIX
from app.runtime.tables import RunStepTable, RunTable
from tests.helpers.agent_app import (
    CHAT_MODEL,
    grant,
    graph_with_model,
    install_fake_targets,
    user_subject,
)
from tests.helpers.agent_seed import seed_agent, seed_run
from tests.helpers.knowledge_app import create_user
from tests.helpers.runtime_app import FAKE_ANSWER, FakeEngine, RuntimeTestApp, build_runtime_app

pytestmark = pytest.mark.integration


@pytest.fixture
async def rapp(
    pg_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[RuntimeTestApp]:
    harness = build_runtime_app(pg_session_factory, settings=test_settings)
    harness.targets = install_fake_targets(monkeypatch)
    harness.targets.add(CHAT_MODEL)
    try:
        yield harness
    finally:
        await harness.aclose()


async def _debugger(rapp: RuntimeTestApp, username: str = "builder") -> UserRecord:
    """能用测试模型的人：编译临时快照时按他的权限查模型。"""
    user = await create_user(rapp.factory, username, permissions={"agent.create"})
    await grant(rapp.factory, ResourceType.MODEL, CHAT_MODEL, user_subject(user), Level.USE)
    return user


async def _agent(
    rapp: RuntimeTestApp,
    owner: UserRecord,
    *,
    kind: AgentKind = AgentKind.CHAT,
    graph: Graph | None = None,
) -> AgentTable:
    async with rapp.factory() as session:
        agent = await seed_agent(
            session, owner_id=owner.id, kind=kind, graph=graph or graph_with_model(kind)
        )
        await session.commit()
    return agent


def _debug_url(agent: AgentTable) -> str:
    return f"{RUNTIME_API_PREFIX}/agents/{agent.id}/debug-runs"


def _run_url(run_id: object, suffix: str = "") -> str:
    return f"{RUNTIME_API_PREFIX}/runs/{run_id}{suffix}"


def _frames(body: str) -> list[tuple[str, str]]:
    """SSE 正文拆成（事件名, data）；注释行（ping）跳过。"""
    found: list[tuple[str, str]] = []
    for block in body.strip().split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if not line.startswith(":")
        )
        if fields:
            found.append((fields["event"], fields["data"]))
    return found


async def _runs(factory: async_sessionmaker[AsyncSession]) -> list[RunTable]:
    async with factory() as session:
        return list((await session.execute(select(RunTable))).scalars().all())


async def _start(client: httpx.AsyncClient, agent: AgentTable, **body: Any) -> httpx.Response:
    payload = {"draft_revision": 1, "inputs": {"query": "你好"}, **body}
    return await client.post(_debug_url(agent), json=payload)


async def test_debug_run_end_to_end(rapp: RuntimeTestApp) -> None:
    owner = await _debugger(rapp)
    agent = await _agent(rapp, owner)
    client = await rapp.login(owner)

    created = await _start(client, agent)
    assert created.status_code == HTTPStatus.ACCEPTED, created.text
    run_id, session_id = created.json()["run_id"], created.json()["debug_session_id"]
    await rapp.settle()

    detail = (await client.get(_run_url(run_id))).json()
    assert detail["status"] == "succeeded"
    assert detail["answer"] == FAKE_ANSWER
    assert (detail["debug"], detail["mode"], detail["debug_session_id"]) == (
        True,
        "full",
        session_id,
    )
    assert detail["inputs"] == {"query": "你好", "files": []}
    assert detail["agent_version_id"] is None

    events = await client.get(_run_url(run_id, "/events"))
    assert events.status_code == HTTPStatus.OK
    assert events.headers["content-type"].startswith("text/event-stream")
    assert [name for name, _ in _frames(events.text)] == ["run.start", "delta", "run.end"]

    # 同一调试会话接着问，历史列表按会话过滤，新的在前
    again = await _start(client, agent, debug_session_id=session_id)
    assert again.json()["debug_session_id"] == session_id
    await rapp.settle()
    listed = (await client.get(_debug_url(agent), params={"debug_session_id": session_id})).json()
    assert [item["id"] for item in listed["items"]] == [again.json()["run_id"], run_id]
    assert listed["total"] == 2
    assert all(item["status"] == "succeeded" for item in listed["items"])


async def test_stale_draft_revision_is_412_and_creates_nothing(rapp: RuntimeTestApp) -> None:
    owner = await _debugger(rapp)
    agent = await _agent(rapp, owner)
    client = await rapp.login(owner)
    response = await _start(client, agent, draft_revision=2)
    assert response.status_code == HTTPStatus.PRECONDITION_FAILED
    assert response.json()["code"] == "ETAG_MISMATCH"
    assert await _runs(rapp.factory) == []


async def test_invalid_graph_inputs_or_mode_are_400(rapp: RuntimeTestApp) -> None:
    owner = await _debugger(rapp)
    client = await rapp.login(owner)
    # 默认草稿没选模型，发布校验不通过
    without_model = await _agent(rapp, owner, graph=default_graph(AgentKind.CHAT))
    response = await _start(client, without_model)
    assert (response.status_code, response.json()["code"]) == (400, "GRAPH_INVALID")
    agent = await _agent(rapp, owner)
    no_query = await _start(client, agent, inputs={})
    assert (no_query.status_code, no_query.json()["code"]) == (400, "RUN_INPUT_INVALID")
    assert no_query.json()["field"] == "query"
    for mode, node_id in (("single_node", None), ("single_node", "start"), ("from_node", "gone")):
        bad = await _start(client, agent, mode=mode, node_id=node_id, base_run_id=str(uuid.uuid4()))
        assert (bad.status_code, bad.json()["code"]) == (400, "DEBUG_NODE_INVALID"), (mode, node_id)
    assert await _runs(rapp.factory) == []


async def test_concurrent_debug_runs_are_capped_per_user(rapp: RuntimeTestApp) -> None:
    owner = await _debugger(rapp)
    agent = await _agent(rapp, owner)
    client = await rapp.login(owner)
    limit = rapp.settings.runtime_debug_concurrency_per_user
    async with rapp.factory() as session:
        busy = [
            await seed_run(session, agent, created_by=owner.id, status=RunStatus.RUNNING)
            for _ in range(limit)
        ]
        await session.commit()
    refused = await _start(client, agent)
    assert refused.status_code == HTTPStatus.TOO_MANY_REQUESTS
    assert refused.json()["code"] == "DEBUG_RUN_LIMIT"
    # 别人的调试运行不占这个人的名额；结束一个以后又能建
    other = await _debugger(rapp, "other")
    other_agent = await _agent(rapp, other)
    assert (await _start(await rapp.login(other), other_agent)).status_code == HTTPStatus.ACCEPTED
    async with rapp.factory() as session:
        await session.execute(
            update(RunTable)
            .where(RunTable.id == busy[0].id)
            .values(status=RunStatus.SUCCEEDED.value, ended_at=func.now())
        )
        await session.commit()
    assert (await _start(client, agent)).status_code == HTTPStatus.ACCEPTED
    await rapp.settle()


async def test_foreign_or_invalid_debug_session_is_not_reused(rapp: RuntimeTestApp) -> None:
    owner = await _debugger(rapp)
    agent = await _agent(rapp, owner)
    other = await _debugger(rapp, "other")
    other_agent = await _agent(rapp, other)
    theirs = await _start(await rapp.login(other), other_agent)
    their_session = theirs.json()["debug_session_id"]
    client = await rapp.login(owner)
    for given in (their_session, "not-a-uuid"):
        mine = await _start(client, agent, debug_session_id=given)
        assert mine.status_code == HTTPStatus.ACCEPTED
        assert mine.json()["debug_session_id"] not in {their_session, given}
    await rapp.settle()


async def test_task_debug_run_goes_to_the_runtime_queue(rapp: RuntimeTestApp) -> None:
    owner = await _debugger(rapp)
    agent = await _agent(rapp, owner, kind=AgentKind.TASK)
    client = await rapp.login(owner)
    created = await _start(client, agent, inputs={"input": "整理纪要"})
    assert created.status_code == HTTPStatus.ACCEPTED, created.text
    run_id = created.json()["run_id"]
    assert [(sent.name, sent.args) for sent in rapp.queue.take()] == [(EXECUTE_RUN_TASK, (run_id,))]
    assert (await client.get(_run_url(run_id))).json()["status"] == "queued"

    rapp.queue.fail = True
    failed = await _start(client, agent, inputs={"input": "再来一次"})
    failed_id = failed.json()["run_id"]
    detail = (await client.get(_run_url(failed_id))).json()
    assert detail["status"] == "failed"
    assert detail["error"]["code"] == RunErrorCode.INTERNAL_ERROR.value
    assert [event.event_type for event in await rapp.stream(failed_id)] == ["run.error"]


async def test_cancel_queued_and_ended_runs(rapp: RuntimeTestApp) -> None:
    owner = await _debugger(rapp)
    agent = await _agent(rapp, owner)
    client = await rapp.login(owner)
    async with rapp.factory() as session:
        queued = await seed_run(session, agent, created_by=owner.id)
        ended = await seed_run(session, agent, created_by=owner.id, status=RunStatus.SUCCEEDED)
        await session.commit()
    engine = rapp.engine
    assert isinstance(engine, FakeEngine)
    for run in (queued, ended):
        response = await client.post(_run_url(run.id, "/cancel"))
        assert response.status_code == HTTPStatus.ACCEPTED
        assert response.content == b""
    assert engine.cancelled == [queued.id]
    assert (await client.get(_run_url(queued.id))).json()["status"] == "cancelled"
    assert (await client.get(_run_url(ended.id))).json()["status"] == "succeeded"


async def test_steps_are_listed_in_start_order(rapp: RuntimeTestApp) -> None:
    owner = await _debugger(rapp)
    agent = await _agent(rapp, owner)
    client = await rapp.login(owner)
    start = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    async with rapp.factory() as session:
        run = await seed_run(session, agent, created_by=owner.id, status=RunStatus.SUCCEEDED)
        other = await seed_run(session, agent, created_by=owner.id, status=RunStatus.SUCCEEDED)
        later = RunStepTable(
            run_id=run.id,
            node_id="agent",
            node_type="agent",
            attempt=1,
            status=StepStatus.SUCCEEDED.value,
            input={"query": "你好"},
            output={"text": "答"},
            usage={"input_tokens": 9, "output_tokens": 4},
            started_at=start + timedelta(seconds=1),
            ended_at=start + timedelta(seconds=2),
        )
        first = RunStepTable(
            run_id=run.id,
            node_id="start",
            node_type="start",
            attempt=1,
            status=StepStatus.SUCCEEDED.value,
            input={},
            output={"query": "你好"},
            usage={},
            started_at=start,
            ended_at=start,
        )
        foreign = RunStepTable(
            run_id=other.id,
            node_id="start",
            node_type="start",
            attempt=1,
            status=StepStatus.SUCCEEDED.value,
            input={},
            output={},
            usage={},
            started_at=start,
        )
        session.add_all([later, first, foreign])
        await session.commit()
    steps = (await client.get(_run_url(run.id, "/steps"))).json()
    assert [step["node_id"] for step in steps] == ["start", "agent"]
    assert steps[1]["tokens"] == {"input": 9, "output": 4}
    assert steps[1]["elapsed_ms"] == 1000
    detail = (await client.get(_run_url(run.id, f"/steps/{later.id}"))).json()
    assert detail["output"] == {"text": "答"}
    for step_id in (foreign.id, uuid.uuid4(), "not-a-uuid"):
        missing = await client.get(_run_url(run.id, f"/steps/{step_id}"))
        assert missing.status_code == HTTPStatus.NOT_FOUND
        assert missing.json()["code"] == "RUN_STEP_NOT_FOUND"


async def test_expired_stream_gets_the_terminal_event_from_the_database(
    rapp: RuntimeTestApp,
) -> None:
    owner = await _debugger(rapp)
    agent = await _agent(rapp, owner)
    client = await rapp.login(owner)
    async with rapp.factory() as session:
        run = await seed_run(session, agent, created_by=owner.id, status=RunStatus.FAILED)
        run.error_code = RunErrorCode.MODEL_UNAVAILABLE.value
        run.error_message = "模型暂时不可用"
        run.ended_at = datetime.now(UTC)
        await session.commit()
    events = await client.get(_run_url(run.id, "/events"), headers={"Last-Event-ID": "9-0"})
    frames = _frames(events.text)
    assert [name for name, _ in frames] == ["run.error"]
    assert '"code":"MODEL_UNAVAILABLE"' in frames[0][1]
    assert '"retryable":true' in frames[0][1]
    assert events.text.startswith(f"id: {round(run.ended_at.timestamp() * 1000)}-0\n")


async def test_debug_run_history_pages_by_cursor(rapp: RuntimeTestApp) -> None:
    owner = await _debugger(rapp)
    agent = await _agent(rapp, owner)
    client = await rapp.login(owner)
    async with rapp.factory() as session:
        seeded = [
            await seed_run(session, agent, created_by=owner.id, status=RunStatus.SUCCEEDED)
            for _ in range(3)
        ]
        await session.commit()
    newest_first = [str(run.id) for run in reversed(seeded)]
    first = (await client.get(_debug_url(agent), params={"limit": 2})).json()
    assert [item["id"] for item in first["items"]] == newest_first[:2]
    assert (first["has_more"], first["total"]) == (True, 3)
    second = (
        await client.get(_debug_url(agent), params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    assert [item["id"] for item in second["items"]] == newest_first[2:]
    assert (second["has_more"], second["next_cursor"]) == (False, None)
    bad = await client.get(_debug_url(agent), params={"cursor": "not-a-cursor"})
    assert bad.status_code == HTTPStatus.BAD_REQUEST
