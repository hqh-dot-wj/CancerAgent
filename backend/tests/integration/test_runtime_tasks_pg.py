"""巡检、清理、停机和引擎异常的兜底（docs/design/agent-v1.md 第 5.2、11.5、14.9 节），PostgreSQL。

- 巡检：心跳超时的 running、过了心跳超时还没启动的对话型 queued、排队太久的调试运行标为中断，
  还开着的步骤标 failed（INTERRUPTED），发 run.error；正常的、排队中的正式任务型不动；
- 清理：调试运行和任务型运行过了保留期分批删除，步骤随之删除；还在跑的、对话型正式运行不删；
  每个智能体只留最近 N 次调试运行；子运行不按这两条算，父运行删掉以后跟着删；
- api 进程退出：排空时被取消、引擎没来得及标的运行标为中断；
- 引擎没接住的异常：运行标 failed（INTERNAL_ERROR）并发 run.error。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from http import HTTPStatus
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.enums import AgentKind
from app.agent.tables import AgentTable
from app.core.config import Settings
from app.core.redis import RunEventStream
from app.core.utils import utcnow
from app.runtime import purge_repo, tasks
from app.runtime.deps import shutdown_api_runtime
from app.runtime.endings import SHUTDOWN_MESSAGE
from app.runtime.engine import EngineDeps
from app.runtime.enums import RunErrorCode, RunStatus, StepStatus
from app.runtime.router import RUNTIME_API_PREFIX
from app.runtime.tables import RunStepTable, RunTable
from app.runtime.tasks import purge_expired_runs, reap_stale_runs_once
from tests.conftest import FakeAsyncRedis
from tests.helpers.agent_seed import seed_agent, seed_run, seed_version
from tests.helpers.knowledge_app import create_user
from tests.helpers.runtime_app import FakeEngine, RuntimeTestApp, build_runtime_app

pytestmark = pytest.mark.integration

OWNER = "usr_owner"


async def _age(
    factory: async_sessionmaker[AsyncSession],
    run: RunTable,
    *,
    created: timedelta,
    heartbeat: timedelta | None = None,
) -> None:
    """把运行的建立时间、心跳往前挪（按数据库的时钟，和巡检一致）。"""
    values: dict[str, Any] = {"created_at": func.now() - created}
    if heartbeat is not None:
        values["heartbeat_at"] = func.now() - heartbeat
    async with factory() as session:
        await session.execute(update(RunTable).where(RunTable.id == run.id).values(values))
        await session.commit()


def _step(run: RunTable, node_id: str, status: StepStatus) -> RunStepTable:
    return RunStepTable(
        run_id=run.id, node_id=node_id, node_type="agent", attempt=1, status=status.value
    )


async def _statuses(factory: async_sessionmaker[AsyncSession]) -> dict[uuid.UUID, str]:
    async with factory() as session:
        rows = (await session.execute(select(RunTable.id, RunTable.status))).all()
    return {row.id: row.status for row in rows}


async def test_reaper_interrupts_lost_runs_only(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    factory = pg_session_factory
    events = RunEventStream(FakeAsyncRedis())
    async with factory() as session:
        chat = await seed_agent(session, owner_id=OWNER)
        task = await seed_agent(session, owner_id=OWNER, kind=AgentKind.TASK)
        version = await seed_version(session, task)
        stale = await seed_run(session, chat, created_by=OWNER, status=RunStatus.RUNNING)
        fresh = await seed_run(session, chat, created_by=OWNER, status=RunStatus.RUNNING)
        lost_chat = await seed_run(session, chat, created_by=OWNER)
        new_chat = await seed_run(session, chat, created_by=OWNER)
        waiting_debug = await seed_run(session, task, created_by=OWNER)
        lost_debug = await seed_run(session, task, created_by=OWNER)
        formal_task = await seed_run(session, task, created_by=OWNER, version=version)
        open_steps = [
            _step(stale, "a", StepStatus.RUNNING),
            _step(stale, "b", StepStatus.PAUSED),
            _step(stale, "c", StepStatus.SUCCEEDED),
        ]
        session.add_all(open_steps)
        await session.commit()
    timeout = timedelta(seconds=test_settings.runtime_heartbeat_timeout_seconds)
    await _age(factory, stale, created=timeout * 3, heartbeat=timeout * 2)
    await _age(factory, lost_chat, created=timeout * 2)
    await _age(factory, waiting_debug, created=timeout * 2)
    long_wait = timedelta(seconds=tasks.QUEUED_DEBUG_MAX_SECONDS) * 2
    await _age(factory, lost_debug, created=long_wait)
    await _age(factory, formal_task, created=long_wait)

    ended = await reap_stale_runs_once(factory, events, test_settings)
    assert {run.id for run in ended} == {stale.id, lost_chat.id, lost_debug.id}
    statuses = await _statuses(factory)
    for run in (stale, lost_chat, lost_debug):
        assert statuses[run.id] == RunStatus.INTERRUPTED.value
    for run in (fresh, new_chat, waiting_debug, formal_task):
        assert statuses[run.id] != RunStatus.INTERRUPTED.value
    async with factory() as session:
        steps = (
            await session.execute(select(RunStepTable).where(RunStepTable.run_id == stale.id))
        ).scalars()
        by_node = {step.node_id: step for step in steps}
    assert {node: step.status for node, step in by_node.items()} == {
        "a": StepStatus.FAILED.value,
        "b": StepStatus.FAILED.value,
        "c": StepStatus.SUCCEEDED.value,
    }
    assert by_node["a"].error_code == RunErrorCode.INTERRUPTED.value
    published = await events.read(str(stale.id))
    assert [event.event_type for event in published] == ["run.error"]
    assert published[0].data["status"] == "interrupted"
    assert published[0].data["code"] == RunErrorCode.INTERRUPTED.value
    assert published[0].data["retryable"] is True
    # 再巡检一次没有新的
    assert await reap_stale_runs_once(factory, events, test_settings) == []


async def test_purge_deletes_expired_debug_and_task_runs(
    pg_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = pg_session_factory
    monkeypatch.setattr(tasks, "PURGE_BATCH_SIZE", 2)
    async with factory() as session:
        chat = await seed_agent(session, owner_id=OWNER)
        task = await seed_agent(session, owner_id=OWNER, kind=AgentKind.TASK)
        chat_version = await seed_version(session, chat)
        task_version = await seed_version(session, task)
        old_debug = [
            await seed_run(session, chat, created_by=OWNER, status=RunStatus.SUCCEEDED)
            for _ in range(3)
        ]
        old_running = await seed_run(session, chat, created_by=OWNER, status=RunStatus.RUNNING)
        old_formal_chat = await seed_run(
            session, chat, created_by=OWNER, version=chat_version, status=RunStatus.SUCCEEDED
        )
        old_formal_task = await seed_run(
            session, task, created_by=OWNER, version=task_version, status=RunStatus.FAILED
        )
        recent = await seed_run(session, chat, created_by=OWNER, status=RunStatus.SUCCEEDED)
        session.add(_step(old_debug[0], "a", StepStatus.SUCCEEDED))
        await session.commit()
    expired = timedelta(days=test_settings.runtime_run_retention_days + 1)
    for run in (*old_debug, old_running, old_formal_chat, old_formal_task):
        await _age(factory, run, created=expired)

    report = await purge_expired_runs(factory, test_settings, now=utcnow())
    assert (report.expired, report.over_limit) == (4, 0)
    remaining = await _statuses(factory)
    assert set(remaining) == {old_running.id, old_formal_chat.id, recent.id}
    async with factory() as session:
        assert (await session.execute(select(func.count()).select_from(RunStepTable))).scalar() == 0


async def test_purge_keeps_only_recent_debug_runs_per_agent(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    factory = pg_session_factory
    settings = test_settings.model_copy(update={"runtime_debug_runs_kept_per_agent": 2})
    async with factory() as session:
        agent = await seed_agent(session, owner_id=OWNER)
        other = await seed_agent(session, owner_id=OWNER)
        oldest_running = await seed_run(session, agent, created_by=OWNER, status=RunStatus.RUNNING)
        finished = [
            await seed_run(session, agent, created_by=OWNER, status=RunStatus.SUCCEEDED)
            for _ in range(4)
        ]
        others = [
            await seed_run(session, other, created_by=OWNER, status=RunStatus.SUCCEEDED)
            for _ in range(2)
        ]
        await session.commit()
    for index, run in enumerate([oldest_running, *finished]):
        await _age(factory, run, created=timedelta(minutes=10 - index))

    report = await purge_expired_runs(factory, settings, now=utcnow())
    assert (report.expired, report.over_limit) == (0, 2)
    remaining = set(await _statuses(factory))
    # 最近两次留下；更早的删掉，还在跑的不删；别的智能体不受影响
    assert remaining == {oldest_running.id, finished[2].id, finished[3].id, *(r.id for r in others)}


# ---------------------------------------------------------------- 子运行的清理（第 28.5 节）


async def _adopt(
    factory: async_sessionmaker[AsyncSession], child: RunTable, parent_id: uuid.UUID
) -> None:
    """把运行挂到父运行下，当作父运行调起的子运行。"""
    async with factory() as session:
        stmt = update(RunTable).where(RunTable.id == child.id).values(parent_run_id=parent_id)
        await session.execute(stmt)
        await session.commit()


async def test_purge_deletes_children_after_their_parent(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    factory = pg_session_factory
    async with factory() as session:
        chat = await seed_agent(session, owner_id=OWNER)
        task = await seed_agent(session, owner_id=OWNER, kind=AgentKind.TASK)
        chat_version = await seed_version(session, chat)
        task_version = await seed_version(session, task)
        succeeded, failed, running = RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.RUNNING
        parent = await seed_run(
            session, task, created_by=OWNER, version=task_version, status=succeeded
        )
        child = await seed_run(
            session, chat, created_by=OWNER, version=chat_version, status=succeeded
        )
        grandchild = await seed_run(
            session, task, created_by=OWNER, version=task_version, status=failed
        )
        busy = await seed_run(session, task, created_by=OWNER, version=task_version, status=running)
        recent = await seed_run(
            session, task, created_by=OWNER, version=task_version, status=succeeded
        )
        kept = await seed_run(
            session, chat, created_by=OWNER, version=chat_version, status=succeeded
        )
        session.add(_step(child, "a", StepStatus.SUCCEEDED))
        await session.commit()
    await _adopt(factory, child, parent.id)
    await _adopt(factory, grandchild, child.id)
    await _adopt(factory, busy, parent.id)
    await _adopt(factory, kept, recent.id)
    expired = timedelta(days=test_settings.runtime_run_retention_days + 1)
    # 子运行建得和父运行一样早，但不按自己的类型、时间删
    for run in (parent, child, grandchild, busy):
        await _age(factory, run, created=expired)

    report = await purge_expired_runs(factory, test_settings, now=utcnow())
    # 过期的只有顶层的父运行；它的对话型子运行在最后一步删掉，还在跑的子运行不删
    assert (report.expired, report.over_limit, report.orphans) == (1, 0, 1)
    assert set(await _statuses(factory)) == {grandchild.id, busy.id, recent.id, kept.id}
    async with factory() as session:
        assert (await session.execute(select(func.count()).select_from(RunStepTable))).scalar() == 0

    # 孙运行在子运行删掉以后才成了孤儿：下一次清理删
    report = await purge_expired_runs(factory, test_settings, now=utcnow())
    assert (report.expired, report.over_limit, report.orphans) == (0, 0, 1)
    assert set(await _statuses(factory)) == {busy.id, recent.id, kept.id}


async def test_debug_children_do_not_take_the_targets_slots(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    factory = pg_session_factory
    settings = test_settings.model_copy(update={"runtime_debug_runs_kept_per_agent": 2})
    async with factory() as session:
        caller = await seed_agent(session, owner_id=OWNER)
        target = await seed_agent(session, owner_id=OWNER, kind=AgentKind.TASK)
        parent = await seed_run(session, caller, created_by=OWNER, status=RunStatus.SUCCEEDED)
        own = [
            await seed_run(session, target, created_by=OWNER, status=RunStatus.SUCCEEDED)
            for _ in range(2)
        ]
        children = [
            await seed_run(session, target, created_by=OWNER, status=RunStatus.SUCCEEDED)
            for _ in range(3)
        ]
        await session.commit()
    for index, run in enumerate(own):
        await _age(factory, run, created=timedelta(minutes=10 - index))
    for run in children:
        await _adopt(factory, run, parent.id)

    report = await purge_expired_runs(factory, settings, now=utcnow())
    # 子运行比主人自己的两次调试运行新，但不排名：主人的两次都留下，子运行跟着父运行留下
    assert (report.expired, report.over_limit, report.orphans) == (0, 0, 0)
    everything = {parent.id, *(run.id for run in own), *(run.id for run in children)}
    assert set(await _statuses(factory)) == everything

    # 父运行超出调用方的保留数被删掉：它的子运行在同一次清理的最后一步跟着删
    async with factory() as session:
        newer = [
            await seed_run(session, caller, created_by=OWNER, status=RunStatus.SUCCEEDED)
            for _ in range(2)
        ]
        await session.commit()
    report = await purge_expired_runs(factory, settings, now=utcnow())
    assert (report.expired, report.over_limit, report.orphans) == (0, 1, 3)
    assert set(await _statuses(factory)) == {*(run.id for run in own), *(run.id for run in newer)}


async def test_orphan_children_are_deleted_in_batches(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = pg_session_factory
    async with factory() as session:
        agent = await seed_agent(session, owner_id=OWNER)
        orphans = [
            await seed_run(session, agent, created_by=OWNER, status=RunStatus.SUCCEEDED)
            for _ in range(3)
        ]
        await session.commit()
    for run in orphans:
        await _adopt(factory, run, uuid.uuid4())
    async with factory() as session:
        assert await purge_repo.delete_orphan_child_runs(session, limit=2) == 2
        await session.commit()
    assert len(await _statuses(factory)) == 1


@pytest.fixture
async def rapp(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> AsyncIterator[RuntimeTestApp]:
    harness = build_runtime_app(
        pg_session_factory, settings=test_settings, engine=FakeEngine(gate=asyncio.Event())
    )
    try:
        yield harness
    finally:
        await harness.aclose()


async def _queued_run(rapp: RuntimeTestApp, owner_id: str) -> tuple[AgentTable, RunTable]:
    """调试运行的临时快照按发起人发布：替身引擎复查时要能找到这个人。"""
    async with rapp.factory() as session:
        agent = await seed_agent(session, owner_id=owner_id)
        run = await seed_run(session, agent, created_by=owner_id)
        await session.commit()
    return agent, run


async def test_shutdown_interrupts_runs_the_engine_left_open(rapp: RuntimeTestApp) -> None:
    owner = await create_user(rapp.factory, "owner")
    _, run = await _queued_run(rapp, owner.id)
    engine = rapp.engine
    assert isinstance(engine, FakeEngine)
    await rapp.runtime.launch(run.id, AgentKind.CHAT)
    await asyncio.wait_for(engine.entered.wait(), timeout=5)
    # 排空超时，后台协程被取消；替身引擎不像真引擎那样自己标中断
    assert await rapp.tasks.drain(timeout_seconds=0.01) == 1
    assert await shutdown_api_runtime(rapp.app.state) == 1
    async with rapp.factory() as session:
        row = await session.get(RunTable, run.id)
    assert row is not None
    assert (row.status, row.error_code, row.error_message) == (
        RunStatus.INTERRUPTED.value,
        RunErrorCode.INTERRUPTED.value,
        SHUTDOWN_MESSAGE,
    )
    assert [event.event_type for event in await rapp.stream(str(run.id))] == [
        "run.start",
        "run.error",
    ]
    # 停机以后再启动的运行直接标为中断，不会留在 queued
    _, late = await _queued_run(rapp, owner.id)
    await rapp.runtime.launch(late.id, AgentKind.CHAT)
    assert (await _statuses(rapp.factory))[late.id] == RunStatus.INTERRUPTED.value


class CrashingEngine(FakeEngine):
    """认领以后抛出程序错误，看兜底。"""

    async def start(self, run_id: uuid.UUID, deps: EngineDeps) -> None:
        async with deps.session_factory() as session:
            await session.execute(
                update(RunTable)
                .where(RunTable.id == run_id)
                .values(
                    status=RunStatus.RUNNING.value, heartbeat_at=func.now(), started_at=func.now()
                )
            )
            await session.commit()
        raise RuntimeError("引擎里的程序错误")


async def test_engine_crash_fails_the_run(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> None:
    harness = build_runtime_app(pg_session_factory, settings=test_settings, engine=CrashingEngine())
    try:
        owner = await create_user(harness.factory, "owner")
        async with harness.factory() as session:
            agent = await seed_agent(session, owner_id=owner.id)
            run = await seed_run(session, agent, created_by=owner.id)
            await session.commit()
        await harness.runtime.launch(run.id, AgentKind.CHAT)
        await harness.settle()
        client = await harness.login(owner)
        detail = (await client.get(f"{RUNTIME_API_PREFIX}/runs/{run.id}")).json()
        assert detail["status"] == "failed"
        assert detail["error"]["code"] == RunErrorCode.INTERNAL_ERROR.value
        events = await client.get(f"{RUNTIME_API_PREFIX}/runs/{run.id}/events")
        assert events.status_code == HTTPStatus.OK
        assert "event: run.error" in events.text
    finally:
        await harness.aclose()
