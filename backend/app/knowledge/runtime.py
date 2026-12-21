"""知识库 worker 任务的运行上下文。

Celery 任务函数是同步的薄壳：run_knowledge_task(lambda ctx: 某阶段(ctx, …))，在 worker 进程的
常驻事件循环里执行。阶段函数本身是 async 的、只依赖 KnowledgeWorkerContext，测试里直接 await，
用替身构造上下文；不要在已运行的事件循环里调 run_knowledge_task。
"""

from __future__ import annotations

import threading
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.worker_runtime import (
    CeleryTaskQueue,
    WorkerResources,
    run_in_worker_loop,
    worker_resources,
)
from app.knowledge.ports import ModelHubPort, ObjectStorage, TaskQueue
from app.model_hub.service import (
    ModelHubDeps,
    build_model_hub_service,
    create_model_hub_runtime_state,
)

__all__ = [
    "KnowledgeWorkerContext",
    "context_from_resources",
    "run_knowledge_task",
    "use_worker_context",
]


@dataclass(frozen=True, slots=True)
class KnowledgeWorkerContext:
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    storage: ObjectStorage
    queue: TaskQueue
    model_hub_factory: Callable[[AsyncSession], ModelHubPort]

    def model_hub(self, session: AsyncSession) -> ModelHubPort:
        """在给定会话上拿模型中心门面：计量与冷却由模型中心自己用独立短事务写。"""
        return self.model_hub_factory(session)


def context_from_resources(resources: WorkerResources) -> KnowledgeWorkerContext:
    settings = resources.settings
    key_pool, self_hosted, oauth_cache, catalog_cache = create_model_hub_runtime_state(
        redis_mgr=resources.redis, cipher=resources.cipher
    )
    deps = ModelHubDeps(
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
    return KnowledgeWorkerContext(
        settings=settings,
        session_factory=resources.db.session_factory,
        storage=resources.storage,
        queue=CeleryTaskQueue(),
        model_hub_factory=lambda session: build_model_hub_service(deps, session),
    )


@dataclass(slots=True)
class _ContextHolder:
    resources: WorkerResources | None = None
    context: KnowledgeWorkerContext | None = None
    override: KnowledgeWorkerContext | None = None


_holder = _ContextHolder()
_lock = threading.Lock()


def _current_context() -> KnowledgeWorkerContext:
    """按 worker 资源对象缓存：资源在 fork 后重建时，上下文跟着重建。"""
    if _holder.override is not None:
        return _holder.override
    resources = worker_resources()
    with _lock:
        if _holder.context is None or _holder.resources is not resources:
            _holder.resources = resources
            _holder.context = context_from_resources(resources)
        return _holder.context


def run_knowledge_task[T](fn: Callable[[KnowledgeWorkerContext], Awaitable[T]]) -> T:
    """供同步的 Celery 任务函数调用。"""
    context = _current_context()
    return run_in_worker_loop(lambda: fn(context))


@contextmanager
def use_worker_context(context: KnowledgeWorkerContext) -> Generator[None]:
    """测试里让任务壳改用给定的上下文（同步测试里用，不在事件循环里）。"""
    previous = _holder.override
    _holder.override = context
    try:
        yield
    finally:
        _holder.override = previous
