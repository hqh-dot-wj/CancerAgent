"""运行接口测试的应用（R3）：智能体、运行时两组路由 + SQL 版 IAM 存储 + 真实的智能体、知识库
资源解析器 + 替身引擎 FakeEngine。事件流用 FakeAsyncRedis，模型中心、检索用占位替身。

R1 的引擎接入以后，可以传 engine=app.runtime.engine 换成真的引擎（模型、检索要另给替身）。

用法（集成测试，夹具来自 tests/integration/conftest.py）：

    @pytest.fixture
    async def rapp(pg_session_factory, test_settings, monkeypatch):
        harness = build_runtime_app(pg_session_factory, settings=test_settings)
        harness.targets = install_fake_targets(monkeypatch)
        try:
            yield harness
        finally:
            await harness.aclose()

    owner = await create_user(rapp.factory, "owner")
    client = await rapp.login(owner)

注意：FakeAsyncRedis 的 XREAD 不阻塞。运行没结束、流里又没有新事件时，事件流接口会一直空转，
测试里要等运行结束（settle）以后再读事件流。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Coroutine
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dsl import Snapshot
from app.agent.enums import AgentKind
from app.agent.resources import register_agent_resources
from app.agent.router import router as agent_router
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.core.lifecycle import BackgroundTaskRegistry
from app.core.redis import RunEventStream, StreamEvent
from app.iam.permissions import Level, ResourceType
from app.iam.ports import UserRecord
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRegistry
from app.iam.sessions import RedisSessionStore
from app.knowledge.resources import register_knowledge_resources
from app.runtime.access import make_access_check
from app.runtime.deps import ApiRuntime, EngineEntry
from app.runtime.engine import EngineDeps
from app.runtime.engine.context import NodeError
from app.runtime.engine.events import RunEventName
from app.runtime.enums import RunStatus
from app.runtime.router import router as runtime_router
from app.runtime.tables import RunTable
from tests.conftest import FakeAsyncRedis
from tests.helpers.agent_app import FakeTargets, grant, user_subject
from tests.helpers.knowledge_fakes import RecordingTaskQueue
from tests.helpers.runtime_fakes import UnusedModelHub, UnusedRetrieval
from tests.helpers.toolhub_fakes import UnusedToolhub

FAKE_ANSWER = "你好，我是替身引擎"
FAKE_USAGE = {"input_tokens": 12, "output_tokens": 5, "cost_cny": "0.0001", "active_ms": 30}
SETTLE_TIMEOUT_SECONDS = 5.0


def _event_name(name: RunEventName) -> str:
    return name.value


@dataclass
class FakeEngine:
    """替身引擎，行为对齐第 14.1 节的约定，只是不真的执行图：

    - start：认领 queued 的运行（queued → running，同时写心跳），发 run.start；复查不通过时运行
      失败、发 run.error；否则发 delta（对话型）和 run.end，运行改为 succeeded。gate 不为 None 时
      认领以后等它 set 才往下走；期间收到取消就按取消结束。认领以后 entered 被 set。
    - cancel：写取消标记；queued、paused 的直接改为 cancelled 并发 run.end。
    """

    answer: str = FAKE_ANSWER
    gate: asyncio.Event | None = None
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    started: list[uuid.UUID] = field(default_factory=list)
    cancelled: list[uuid.UUID] = field(default_factory=list)

    async def start(self, run_id: uuid.UUID, deps: EngineDeps) -> None:
        claimed = await _claim(deps.session_factory, run_id)
        if claimed is None:
            return
        self.started.append(run_id)
        self.entered.set()
        kind, state, agent_id = claimed
        key = str(run_id)
        start = _start_data(run_id, agent_id, kind)
        await deps.events.publish(key, _event_name(RunEventName.RUN_START), start)
        error = await _access_error(deps, state, agent_id)
        if error is not None:
            await _fail(deps, run_id, error)
            return
        if self.gate is not None:
            await self.gate.wait()
        if await deps.events.is_cancelled(key):
            await _end(deps, run_id, RunStatus.CANCELLED, kind=kind, answer=None)
            return
        if kind == AgentKind.CHAT:
            delta = {"node_id": "answer", "text": self.answer}
            await deps.events.publish(key, _event_name(RunEventName.DELTA), delta)
        await _end(deps, run_id, RunStatus.SUCCEEDED, kind=kind, answer=self.answer)

    async def resume(self, run_id: uuid.UUID, deps: EngineDeps) -> None:
        raise AssertionError("M2.1 没有暂停的运行")

    async def cancel(self, run_id: uuid.UUID, deps: EngineDeps) -> None:
        self.cancelled.append(run_id)
        await deps.events.request_cancel(str(run_id))
        stmt = (
            update(RunTable)
            .where(
                RunTable.id == run_id,
                RunTable.status.in_([RunStatus.QUEUED.value, RunStatus.PAUSED.value]),
            )
            .values(status=RunStatus.CANCELLED.value, ended_at=func.now())
            .returning(RunTable.kind)
        )
        async with deps.session_factory() as session:
            kind = (await session.execute(stmt)).scalar_one_or_none()
            await session.commit()
        if kind is not None:
            await _publish_end(deps, run_id, RunStatus.CANCELLED, kind=AgentKind(kind), answer=None)


def _start_data(run_id: uuid.UUID, agent_id: uuid.UUID, kind: AgentKind) -> dict[str, Any]:
    return {
        "run_id": str(run_id),
        "agent_id": str(agent_id),
        "agent_version_id": None,
        "kind": kind.value,
        "debug": True,
    }


async def _claim(
    factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> tuple[AgentKind, dict[str, Any], uuid.UUID] | None:
    """改成 running 的同一条语句里写心跳（表上的 ck_run_running_heartbeat）。"""
    stmt = (
        update(RunTable)
        .where(RunTable.id == run_id, RunTable.status == RunStatus.QUEUED.value)
        .values(status=RunStatus.RUNNING.value, heartbeat_at=func.now(), started_at=func.now())
        .returning(RunTable.kind, RunTable.state, RunTable.agent_id)
    )
    async with factory() as session:
        row = (await session.execute(stmt)).one_or_none()
        await session.commit()
    if row is None:
        return None
    return AgentKind(row.kind), dict(row.state or {}), row.agent_id


async def _access_error(
    deps: EngineDeps, state: dict[str, Any], agent_id: uuid.UUID
) -> NodeError | None:
    raw = state.get("snapshot")
    if raw is None:
        return None
    async with deps.session_factory() as session:
        return await deps.access_check(session, Snapshot.model_validate(raw), str(agent_id))


async def _fail(deps: EngineDeps, run_id: uuid.UUID, error: NodeError) -> None:
    stmt = (
        update(RunTable)
        .where(RunTable.id == run_id, RunTable.status == RunStatus.RUNNING.value)
        .values(
            status=RunStatus.FAILED.value,
            ended_at=func.now(),
            error_code=error.code.value,
            error_message=error.message,
        )
        .returning(RunTable.id)
    )
    async with deps.session_factory() as session:
        found = (await session.execute(stmt)).scalar_one_or_none()
        await session.commit()
    if found is not None:
        data = {
            "status": "failed",
            "code": error.code.value,
            "message": error.message,
            "retryable": False,
            "node_id": None,
        }
        await deps.events.publish(str(run_id), _event_name(RunEventName.RUN_ERROR), data)


async def _end(
    deps: EngineDeps,
    run_id: uuid.UUID,
    status: RunStatus,
    *,
    kind: AgentKind,
    answer: str | None,
) -> None:
    chat = kind == AgentKind.CHAT
    stmt = (
        update(RunTable)
        .where(RunTable.id == run_id, RunTable.status == RunStatus.RUNNING.value)
        .values(
            status=status.value,
            ended_at=func.now(),
            answer=answer if chat else None,
            outputs=None if chat or answer is None else {"text": answer},
            usage=dict(FAKE_USAGE),
        )
        .returning(RunTable.id)
    )
    async with deps.session_factory() as session:
        found = (await session.execute(stmt)).scalar_one_or_none()
        await session.commit()
    if found is not None:
        await _publish_end(deps, run_id, status, kind=kind, answer=answer)


async def _publish_end(
    deps: EngineDeps,
    run_id: uuid.UUID,
    status: RunStatus,
    *,
    kind: AgentKind,
    answer: str | None,
) -> None:
    chat = kind == AgentKind.CHAT
    data = {
        "status": status.value,
        "answer": answer if chat else None,
        "outputs": None if chat or answer is None else {"text": answer},
        "usage": {key: FAKE_USAGE[key] for key in ("input_tokens", "output_tokens", "cost_cny")},
        "elapsed_ms": FAKE_USAGE["active_ms"],
    }
    key = str(run_id)
    await deps.events.publish(key, _event_name(RunEventName.RUN_END), data)
    await deps.events.expire_stream(key)


class TrackedTasks(BackgroundTaskRegistry):
    """记下每个后台协程，测试里能等它们跑完。"""

    def __init__(self) -> None:
        super().__init__()
        self.spawned: list[asyncio.Task[Any]] = []

    def spawn[T](self, coro: Coroutine[Any, Any, T], *, name: str | None = None) -> asyncio.Task[T]:
        task = super().spawn(coro, name=name)
        self.spawned.append(task)
        return task


@dataclass
class RuntimeTestApp:
    app: FastAPI
    factory: async_sessionmaker[AsyncSession]
    settings: Settings
    sessions: RedisSessionStore
    redis: FakeAsyncRedis
    events: RunEventStream
    tasks: TrackedTasks
    queue: RecordingTaskQueue
    runtime: ApiRuntime
    engine: EngineEntry
    targets: FakeTargets = field(default_factory=FakeTargets)
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    async def login(self, user: UserRecord) -> httpx.AsyncClient:
        token, _ = await self.sessions.create_session(user.id, ip=None, user_agent=None)
        # 接线或依赖里的异常以 500 响应出现（请求事务照常回滚），而不是在测试里直接抛出
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        client = httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers={"X-Requested-With": "fetch"},
        )
        client.cookies.set(self.settings.resolved_session_cookie_name(), token)
        self.clients.append(client)
        return client

    async def settle(self) -> None:
        """等后台协程里的运行都跑完（对话型在 api 进程里跑）。"""
        async with asyncio.timeout(SETTLE_TIMEOUT_SECONDS):
            await asyncio.gather(*self.tasks.spawned, return_exceptions=True)

    async def stream(self, run_id: str) -> list[StreamEvent]:
        return await self.events.read(run_id)

    async def aclose(self) -> None:
        await self.tasks.drain(timeout_seconds=SETTLE_TIMEOUT_SECONDS)
        await asyncio.gather(*(client.aclose() for client in self.clients))
        self.clients.clear()


def build_runtime_app(
    pg_session_factory: async_sessionmaker[AsyncSession],
    *,
    settings: Settings,
    engine: EngineEntry | None = None,
) -> RuntimeTestApp:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(agent_router)
    app.include_router(runtime_router)
    registry = ResourceRegistry()
    register_agent_resources(registry)
    register_knowledge_resources(registry)
    redis = FakeAsyncRedis()
    sessions = RedisSessionStore.from_settings(redis, settings)
    events = RunEventStream(redis)
    deps = EngineDeps(
        settings=settings,
        session_factory=pg_session_factory,
        events=events,
        model_hub=UnusedModelHub(),
        retrieval=UnusedRetrieval(),
        toolhub=UnusedToolhub(),
        access_check=make_access_check(registry),
    )
    entry: EngineEntry = engine if engine is not None else FakeEngine()
    tasks = TrackedTasks()
    queue = RecordingTaskQueue()
    runtime = ApiRuntime(deps, engine=entry, tasks=tasks, queue=queue)
    app.state.settings = settings
    app.state.db = SimpleNamespace(session_factory=pg_session_factory)
    app.state.iam_store_factory = SqlAlchemyIamStore
    app.state.iam_sessions = sessions
    app.state.iam_resources = registry
    app.state.redis = SimpleNamespace(client=redis, run_events=events)
    app.state.tasks = tasks
    app.state.runtime = runtime
    return RuntimeTestApp(
        app=app,
        factory=pg_session_factory,
        settings=settings,
        sessions=sessions,
        redis=redis,
        events=events,
        tasks=tasks,
        queue=queue,
        runtime=runtime,
        engine=entry,
    )


async def grant_agent(
    factory: async_sessionmaker[AsyncSession], agent_id: uuid.UUID, user: UserRecord, level: Level
) -> None:
    """直接写智能体的授权行（不经过授权接口）。"""
    await grant(factory, ResourceType.AGENT, str(agent_id), user_subject(user), level)
