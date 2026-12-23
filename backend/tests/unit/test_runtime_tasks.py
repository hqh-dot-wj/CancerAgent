"""运行时的任务壳与 api 进程的启动（docs/design/agent-v1.md 第 14.9、14.11 节），不连数据库。

- execute_run 的时限比任务型运行最长的超时（平台上限的 RUNTIME_GRAPH_LIMIT_FACTOR 倍）还长，
  否则会被全局的 300/360 秒杀掉；参数不是合法 id 时放弃；
- 对话型在本进程的后台协程里跑，任务型按名投递到 runtime 队列；
- 停机排空时被取消的运行留在本进程的名单里，等 interrupt_local_runs 补标中断；
- 产出文件的清理用 worker 进程共享的那个对象存储（store-v1.md 10.5）。
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.enums import AgentKind
from app.core.config import RUNTIME_GRAPH_LIMIT_FACTOR, Settings
from app.core.lifecycle import BackgroundTaskRegistry
from app.core.redis import RunEventStream
from app.runtime import tasks
from app.runtime.deps import (
    EXECUTE_RUN_TASK,
    ApiRuntime,
    RuntimeWorkerContext,
    shutdown_api_runtime,
    use_runtime_worker,
)
from app.runtime.engine import EngineDeps
from tests.conftest import FakeAsyncRedis
from tests.helpers.knowledge_fakes import RecordingTaskQueue
from tests.helpers.runtime_fakes import UnusedModelHub, UnusedRetrieval
from tests.helpers.toolhub_fakes import UnusedToolhub
from worker.celery_app import create_celery_app

pytestmark = pytest.mark.unit


@dataclass
class RecordingEngine:
    """start 记下运行 id；block 为真时一直等，模拟正在跑的运行。"""

    block: bool = False
    started: list[uuid.UUID] = field(default_factory=list)

    async def start(self, run_id: uuid.UUID, deps: EngineDeps) -> None:
        self.started.append(run_id)
        if self.block:
            await asyncio.Event().wait()

    async def resume(self, run_id: uuid.UUID, deps: EngineDeps) -> None:
        raise AssertionError("不该调用 resume")

    async def cancel(self, run_id: uuid.UUID, deps: EngineDeps) -> None:
        raise AssertionError("不该调用 cancel")


class _NoDatabase:
    def __call__(self) -> Any:
        raise AssertionError("这个测试不该连数据库")


def _deps(settings: Settings) -> EngineDeps:
    async def no_check(session: Any, snapshot: Any, agent_id: str) -> None:
        raise AssertionError("这个测试不该复查")

    return EngineDeps(
        settings=settings,
        session_factory=_NoDatabase(),
        events=RunEventStream(FakeAsyncRedis()),
        model_hub=UnusedModelHub(),
        retrieval=UnusedRetrieval(),
        toolhub=UnusedToolhub(),
        access_check=no_check,
    )


def test_execute_run_outlives_the_longest_task_run(test_settings: Settings) -> None:
    bound = next(
        meta.le
        for meta in Settings.model_fields["runtime_task_timeout_seconds"].metadata
        if hasattr(meta, "le")
    )
    longest = RUNTIME_GRAPH_LIMIT_FACTOR * bound
    assert longest < tasks.EXECUTE_SOFT_TIME_LIMIT_SECONDS
    assert tasks.EXECUTE_TIME_LIMIT_SECONDS > tasks.EXECUTE_SOFT_TIME_LIMIT_SECONDS
    celery = create_celery_app(broker_url="redis://localhost:6379/1")
    registered = celery.tasks[EXECUTE_RUN_TASK]
    assert registered.soft_time_limit == tasks.EXECUTE_SOFT_TIME_LIMIT_SECONDS
    assert registered.time_limit == tasks.EXECUTE_TIME_LIMIT_SECONDS
    # 未确认的消息过了 visibility_timeout 会被重投，要比最长的任务长
    visibility = celery.conf.broker_transport_options["visibility_timeout"]
    assert visibility > tasks.EXECUTE_TIME_LIMIT_SECONDS
    assert test_settings.runtime_task_timeout_seconds <= bound


def test_execute_run_hands_the_run_to_the_engine(test_settings: Settings) -> None:
    engine = RecordingEngine()
    run_id = uuid.uuid4()
    with use_runtime_worker(RuntimeWorkerContext(_deps(test_settings), engine)):
        tasks.execute_run(str(run_id))
        tasks.execute_run("not-a-uuid")
    assert engine.started == [run_id]


def test_file_purge_uses_the_object_storage_of_the_worker(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = object()
    seen: list[tuple[Any, Any]] = []

    async def purge(factory: Any, objects: Any, *, now: datetime) -> tasks.FilePurgeReport:
        assert now.tzinfo is not None
        seen.append((factory, objects))
        return tasks.FilePurgeReport(expired=2, orphans=1)

    monkeypatch.setattr(tasks, "worker_resources", lambda: SimpleNamespace(storage=storage))
    monkeypatch.setattr(tasks, "purge_expired_run_files", purge)
    deps = _deps(test_settings)
    with use_runtime_worker(RuntimeWorkerContext(deps, RecordingEngine())):
        assert tasks.purge_run_files() == {"expired": 2, "orphans": 1}
    assert seen == [(deps.session_factory, storage)]


async def test_chat_runs_in_process_and_task_runs_go_to_the_queue(
    test_settings: Settings,
) -> None:
    engine = RecordingEngine()
    queue = RecordingTaskQueue()
    registry = BackgroundTaskRegistry()
    runtime = ApiRuntime(_deps(test_settings), engine=engine, tasks=registry, queue=queue)
    chat_run, task_run = uuid.uuid4(), uuid.uuid4()
    await runtime.launch(chat_run, AgentKind.CHAT)
    await runtime.launch(task_run, AgentKind.TASK)
    await registry.drain(timeout_seconds=1.0)
    assert engine.started == [chat_run]
    assert [(sent.name, sent.args) for sent in queue.sent] == [(EXECUTE_RUN_TASK, (str(task_run),))]
    assert runtime.local_runs == frozenset()


async def test_cancelled_runs_stay_listed_for_the_shutdown_fallback(
    test_settings: Settings,
) -> None:
    registry = BackgroundTaskRegistry()
    runtime = ApiRuntime(
        _deps(test_settings),
        engine=RecordingEngine(block=True),
        tasks=registry,
        queue=RecordingTaskQueue(),
    )
    run_id = uuid.uuid4()
    await runtime.launch(run_id, AgentKind.CHAT)
    await asyncio.sleep(0)
    assert runtime.local_runs == {run_id}
    assert await registry.drain(timeout_seconds=0.01) == 1
    assert runtime.local_runs == {run_id}


async def test_shutdown_without_runtime_is_a_no_op() -> None:
    class State:
        pass

    assert await shutdown_api_runtime(State()) == 0
