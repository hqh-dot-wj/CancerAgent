"""引擎依赖的装配（docs/design/agent-v1.md 第 10.2、14.1、14.9、14.11 节）。

- EngineDeps：api 进程从 app.state 装配（install_api_runtime），worker 从 worker 的资源装配。
- 模型中心、检索的门面每次调用自己开短会话：一次运行可能跑几分钟，不能占着请求的会话；
  流式调用在流结束以后才关会话。
- 引擎经 EngineEntry 调用：默认就是 app.runtime.engine 这个模块，测试和集成前换成假引擎。
- ApiRuntime：api 进程里的运行时。对话型在本进程的后台协程里跑，任务型投递到 worker；
  记下本进程正在跑的运行，正常退出时把它们标为中断，不等巡检。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.enums import AgentKind
from app.core.config import Settings
from app.core.lifecycle import BackgroundTaskRegistry
from app.core.redis import RunEventStream
from app.core.worker_runtime import WorkerResources, run_in_worker_loop, worker_resources
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRegistry
from app.knowledge.retrieval import RetrievalRequest, RetrievalResult, RetrievalService
from app.model_hub.domain import ChatRequest, ChatResponse, ChatStreamEvent
from app.model_hub.service import (
    ModelHubDeps,
    build_model_hub_service,
    create_model_hub_runtime_state,
)
from app.resolvers import register_all_resolvers
from app.runtime import endings, engine
from app.runtime.access import IamStoreFactory, make_access_check
from app.runtime.engine import EngineDeps
from app.runtime.enums import RunErrorCode
from app.toolhub.service import (
    ToolhubDeps,
    ToolhubService,
    build_toolhub_service,
    installed_toolhub_service,
)

__all__ = [
    "EXECUTE_RUN_TASK",
    "REAL_ENGINE",
    "ApiRuntime",
    "EngineEntry",
    "RunQueue",
    "RuntimeWorkerContext",
    "SessionModelHub",
    "SessionRetrieval",
    "api_engine_deps",
    "build_engine_deps",
    "install_api_runtime",
    "run_engine_guarded",
    "run_runtime_task",
    "shutdown_api_runtime",
    "use_runtime_worker",
    "worker_engine_deps",
    "worker_resource_registry",
]

logger = logging.getLogger(__name__)

# 和 worker/celery_app.py 的 task_routes 一致：只有它进 runtime 队列
EXECUTE_RUN_TASK = "app.runtime.tasks.execute_run"
ENGINE_CRASH_MESSAGE = "运行时内部错误"
DISPATCH_FAILED_MESSAGE = "任务没能投递到执行队列，请稍后重试"

SessionFactory = async_sessionmaker[AsyncSession]


class EngineEntry(Protocol):
    """引擎的三个入口（第 14.1 节）。app.runtime.engine 模块本身就满足它。"""

    async def start(self, run_id: uuid.UUID, deps: EngineDeps) -> None: ...

    async def resume(self, run_id: uuid.UUID, deps: EngineDeps) -> None: ...

    async def cancel(self, run_id: uuid.UUID, deps: EngineDeps) -> None: ...


REAL_ENGINE: EngineEntry = engine


class RunQueue(Protocol):
    """按任务名投递（CeleryTaskQueue）：失败时自己记日志、返回 False。"""

    async def send(
        self, name: str, args: Sequence[str | int] = (), *, countdown: float | None = None
    ) -> bool: ...


# ---------------------------------------------------------------- 门面


class SessionModelHub:
    """RuntimeModelHub：每次调用开一个短会话；计量、冷却由模型中心自己用独立短事务写。"""

    def __init__(self, factory: SessionFactory, model_hub: ModelHubDeps) -> None:
        self._factory = factory
        self._model_hub = model_hub

    async def chat(self, request: ChatRequest) -> ChatResponse:
        async with self._factory() as session:
            response = await build_model_hub_service(self._model_hub, session).chat(request)
            await session.commit()
        return response

    async def chat_stream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
        """会话在流结束（或被关闭）以后才关。"""
        async with self._factory() as session:
            service = build_model_hub_service(self._model_hub, session)
            async for event in service.chat_stream(request):
                yield event
            await session.commit()


class SessionRetrieval:
    """RuntimeRetrieval：每次检索开一个短会话；发起人的 Principal 在 request 里。"""

    def __init__(
        self, factory: SessionFactory, model_hub: ModelHubDeps, settings: Settings
    ) -> None:
        self._factory = factory
        self._model_hub = model_hub
        self._settings = settings

    async def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        async with self._factory() as session:
            hub = build_model_hub_service(self._model_hub, session)
            result = await RetrievalService(session, hub, self._settings).retrieve(request)
            await session.commit()
        return result


# ---------------------------------------------------------------- EngineDeps


def build_engine_deps(
    *,
    settings: Settings,
    factory: SessionFactory,
    events: RunEventStream,
    model_hub: ModelHubDeps,
    toolhub: ToolhubService,
    resources: ResourceRegistry,
    store_factory: IamStoreFactory = SqlAlchemyIamStore,
) -> EngineDeps:
    """resources 要登记和 app.state.iam_resources 同一批解析器：复查经它们取知识库等资源。"""
    return EngineDeps(
        settings=settings,
        session_factory=factory,
        events=events,
        model_hub=SessionModelHub(factory, model_hub),
        retrieval=SessionRetrieval(factory, model_hub, settings),
        toolhub=toolhub,
        access_check=make_access_check(resources, store_factory, toolhub=toolhub),
    )


def api_engine_deps(state: Any) -> EngineDeps:
    """从 app.state 装配：数据库、Redis、模型中心的运行期状态、IAM 存储和解析器都要已经就绪。"""
    model_hub = ModelHubDeps.from_app_state(state)
    if model_hub is None:
        raise RuntimeError("数据库或信封加密器还没装配，不能装配运行时")
    settings: Settings = state.settings
    events: RunEventStream = state.redis.run_events
    resources: ResourceRegistry = state.iam_resources
    store_factory: IamStoreFactory = state.iam_store_factory
    toolhub = installed_toolhub_service(state)
    if toolhub is None:
        raise RuntimeError("toolhub 还没装配，不能装配运行时")
    return build_engine_deps(
        settings=settings,
        factory=model_hub.session_factory or state.db.session_factory,
        events=events,
        model_hub=model_hub,
        toolhub=toolhub,
        resources=resources,
        store_factory=store_factory,
    )


def worker_resource_registry() -> ResourceRegistry:
    """worker 里没有 app.state：和 app/main.py 一样经 app.resolvers 登记全部解析器。"""
    registry = ResourceRegistry()
    register_all_resolvers(registry)
    return registry


def _worker_model_hub(resources: WorkerResources) -> ModelHubDeps:
    """和 app/knowledge/runtime.py 的装配相同：worker 里没有 app.state。"""
    settings = resources.settings
    key_pool, self_hosted, oauth_cache, catalog_cache = create_model_hub_runtime_state(
        redis_mgr=resources.redis, cipher=resources.cipher
    )
    return ModelHubDeps(
        cipher=resources.cipher,
        session_factory=resources.db.session_factory,
        redis_mgr=resources.redis,
        storage=resources.storage,
        key_pool=key_pool,
        self_hosted=self_hosted,
        oauth_cache=oauth_cache,
        catalog_cache=catalog_cache,
        http_client_pool=resources.http_client_pool,
        allowed_cidrs=settings.self_hosted_cidr_list(),
        require_explicit_cidr=settings.app_env == "prod",
    )


def worker_toolhub(resources: WorkerResources) -> ToolhubService:
    """worker 里各自装配一份：没有 app.state。"""
    return build_toolhub_service(
        ToolhubDeps(
            settings=resources.settings,
            session_factory=resources.db.session_factory,
            cipher=resources.cipher,
            grant_store_factory=SqlAlchemyIamStore,
            redis_mgr=resources.redis,
            storage=resources.storage,
        )
    )


def worker_engine_deps(resources: WorkerResources) -> EngineDeps:
    return build_engine_deps(
        settings=resources.settings,
        factory=resources.db.session_factory,
        events=resources.redis.run_events,
        model_hub=_worker_model_hub(resources),
        toolhub=worker_toolhub(resources),
        resources=worker_resource_registry(),
    )


async def run_engine_guarded(entry: EngineEntry, deps: EngineDeps, run_id: uuid.UUID) -> None:
    """引擎没接住的异常（程序错误）兜底：记日志，运行还没结束就标为 failed（INTERNAL_ERROR）。

    进程退出时的取消（CancelledError）不在这里处理：由 shutdown_api_runtime 标为中断。
    """
    try:
        await entry.start(run_id, deps)
    except Exception:
        logger.exception("运行 %s 的引擎异常退出", run_id)
        await endings.fail_run(
            deps.session_factory,
            deps.events,
            run_id,
            code=RunErrorCode.INTERNAL_ERROR,
            message=ENGINE_CRASH_MESSAGE,
        )


# ---------------------------------------------------------------- api 进程


class ApiRuntime:
    """api 进程里的运行时，挂在 app.state.runtime（install_api_runtime）。"""

    def __init__(
        self,
        deps: EngineDeps,
        *,
        engine: EngineEntry,
        tasks: BackgroundTaskRegistry,
        queue: RunQueue,
    ) -> None:
        self.deps = deps
        self.engine = engine
        self._tasks = tasks
        self._queue = queue
        self._local: set[uuid.UUID] = set()

    @property
    def local_runs(self) -> frozenset[uuid.UUID]:
        """本进程后台协程里还没跑完的运行。"""
        return frozenset(self._local)

    async def launch(self, run_id: uuid.UUID, kind: AgentKind) -> None:
        """提交运行之后调用：对话型在本进程的后台协程里跑，任务型投递到 worker。"""
        if kind == AgentKind.CHAT:
            await self._spawn(run_id)
            return
        if not await self._queue.send(EXECUTE_RUN_TASK, (str(run_id),)):
            await endings.fail_run(
                self.deps.session_factory,
                self.deps.events,
                run_id,
                code=RunErrorCode.INTERNAL_ERROR,
                message=DISPATCH_FAILED_MESSAGE,
            )

    async def _spawn(self, run_id: uuid.UUID) -> None:
        job = run_engine_guarded(self.engine, self.deps, run_id)
        try:
            task = self._tasks.spawn(job, name=f"run:{run_id}")
        except RuntimeError:
            # 正在停机排空，不再接新的后台协程
            await endings.interrupt_local(self.deps.session_factory, self.deps.events, [run_id])
            return
        self._local.add(run_id)
        task.add_done_callback(lambda done: self._forget(run_id, done))

    def _forget(self, run_id: uuid.UUID, task: asyncio.Task[None]) -> None:
        """被取消的（停机排空时）留着：引擎没来得及标中断的，由 interrupt_local_runs 补上。"""
        if not task.cancelled():
            self._local.discard(run_id)

    async def cancel(self, run_id: uuid.UUID) -> None:
        await self.engine.cancel(run_id, self.deps)

    async def interrupt_local_runs(self) -> int:
        """把本进程还没跑完的运行标为中断，返回标了几个；已经结束的（引擎自己标过的）不动。"""
        if not self._local:
            return 0
        run_ids, self._local = sorted(self._local), set()
        ended = await endings.interrupt_local(self.deps.session_factory, self.deps.events, run_ids)
        return len(ended)


def install_api_runtime(state: Any, *, entry: EngineEntry = REAL_ENGINE) -> ApiRuntime:
    """lifespan 里在数据库、Redis、模型中心、IAM 都装配好之后调用。"""
    runtime = ApiRuntime(
        api_engine_deps(state), engine=entry, tasks=state.tasks, queue=state.task_queue
    )
    state.runtime = runtime
    return runtime


async def shutdown_api_runtime(state: Any) -> int:
    """lifespan 退出时调用（排空后台协程之后、关闭 Redis 和数据库之前），返回标为中断的运行数。"""
    runtime = getattr(state, "runtime", None)
    if not isinstance(runtime, ApiRuntime):
        return 0
    try:
        return await runtime.interrupt_local_runs()
    except Exception:
        logger.warning("退出时没能把本进程的运行标为中断，等巡检处理", exc_info=True)
        return 0


# ---------------------------------------------------------------- worker


@dataclass(frozen=True, slots=True)
class RuntimeWorkerContext:
    deps: EngineDeps
    engine: EngineEntry


@dataclass(slots=True)
class _ContextHolder:
    resources: WorkerResources | None = None
    context: RuntimeWorkerContext | None = None
    override: RuntimeWorkerContext | None = None


_holder = _ContextHolder()
_lock = threading.Lock()


def _current_context() -> RuntimeWorkerContext:
    """按 worker 资源对象缓存：资源在 fork 后重建时，上下文跟着重建。"""
    if _holder.override is not None:
        return _holder.override
    resources = worker_resources()
    with _lock:
        if _holder.context is None or _holder.resources is not resources:
            _holder.resources = resources
            _holder.context = RuntimeWorkerContext(worker_engine_deps(resources), REAL_ENGINE)
        return _holder.context


def run_runtime_task[T](fn: Callable[[RuntimeWorkerContext], Awaitable[T]]) -> T:
    """供同步的 Celery 任务函数调用；不要在已经运行的事件循环里调。"""
    context = _current_context()
    return run_in_worker_loop(lambda: fn(context))


@contextmanager
def use_runtime_worker(context: RuntimeWorkerContext) -> Generator[None]:
    """测试里让任务壳改用给定的上下文（同步测试里用，不在事件循环里）。"""
    previous = _holder.override
    _holder.override = context
    try:
        yield
    finally:
        _holder.override = previous
