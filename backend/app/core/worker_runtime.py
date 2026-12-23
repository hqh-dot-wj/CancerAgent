"""Celery worker 进程级运行时：常驻事件循环、共享资源、带类型的任务注册与按名投递。

为什么常驻事件循环：asyncio.run 每次新建循环，数据库连接池和 Redis 连接都绑在创建它们的循环上，
跨任务复用会出错；每个任务重建连接池又太贵。这里每个 worker 进程一个循环，任务之间复用资源。

- Windows 上 psycopg 异步模式要 Selector 循环，开发时 worker 用 `--pool=solo`。
  Windows 上 Celery 没有事件中枢，带 countdown 的任务（如 OCR 轮询）由单独的定时线程直接执行，
  会和主线程正在跑的任务同时用这个循环：run_in_worker_loop 加锁排队，后来的等前一个跑完。
- prefork 子进程是 fork 出来的：按进程号判断，子进程第一次用时重新创建循环和资源。
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import anyio
from celery import current_app, shared_task
from celery.signals import worker_process_shutdown, worker_shutdown

from app.core.config import Settings, get_settings
from app.core.crypto import EnvelopeCipher
from app.core.database import DatabaseManager
from app.core.http_client import HttpClientPool
from app.core.redis import RedisManager
from app.core.storage import S3StorageClient
from app.core.tasks import BaseTask

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class WorkerResources:
    """一个 worker 进程共享的基础设施客户端（都在本进程的常驻循环里使用）。"""

    settings: Settings
    db: DatabaseManager
    redis: RedisManager
    storage: S3StorageClient
    cipher: EnvelopeCipher
    http_client_pool: HttpClientPool

    async def aclose(self) -> None:
        await self.http_client_pool.aclose()
        await self.redis.aclose()
        await self.db.dispose()


@dataclass(slots=True)
class _ProcessState:
    pid: int = 0
    loop: asyncio.AbstractEventLoop | None = None
    resources: WorkerResources | None = None


_state = _ProcessState()
_lock = threading.Lock()
# 同一时刻只让一个线程跑这个循环；可重入，同线程嵌套调用照旧由 asyncio 报「循环已在运行」
_run_lock = threading.RLock()


def _new_loop() -> asyncio.AbstractEventLoop:
    if sys.platform == "win32":
        return asyncio.SelectorEventLoop()
    return asyncio.new_event_loop()


def _current_state() -> _ProcessState:
    """fork 出来的子进程继承了父进程的对象，但不能用：按进程号重建。"""
    pid = os.getpid()
    with _lock:
        if _state.pid != pid:
            _state.pid = pid
            _state.loop = None
            _state.resources = None
        if _state.loop is None or _state.loop.is_closed():
            _state.loop = _new_loop()
        return _state


def run_in_worker_loop[T](factory: Callable[[], Awaitable[T]]) -> T:
    """在本进程的常驻事件循环里跑一个协程，供同步的 Celery 任务函数调用。"""
    loop = _current_state().loop
    if loop is None:  # pragma: no cover - _current_state 保证非空
        raise RuntimeError("worker 事件循环未就绪")

    async def _runner() -> T:
        return await factory()

    with _run_lock:
        return loop.run_until_complete(_runner())


def worker_resources(settings: Settings | None = None) -> WorkerResources:
    """本进程共享的资源，首次调用时按配置创建；测试可以传入自己的配置。"""
    state = _current_state()
    with _lock:
        if state.resources is None:
            active = settings or get_settings()
            state.resources = WorkerResources(
                settings=active,
                db=DatabaseManager(active),
                redis=RedisManager(active),
                storage=S3StorageClient(active),
                cipher=EnvelopeCipher(
                    active_version=active.encryption_master_key_version,
                    key_ring=active.master_key_ring(),
                ),
                http_client_pool=HttpClientPool(),
            )
        return state.resources


def shutdown_worker_runtime() -> None:
    """关闭本进程的资源与循环；可重复调用。"""
    state = _state
    if state.pid != os.getpid():
        return
    loop, resources = state.loop, state.resources
    state.resources = None
    state.loop = None
    if loop is None or loop.is_closed():
        return
    try:
        if resources is not None:
            loop.run_until_complete(resources.aclose())
    except Exception:
        logger.warning("worker 资源关闭失败", exc_info=True)
    finally:
        loop.close()


def _on_worker_exit(**_: Any) -> None:
    shutdown_worker_runtime()


worker_process_shutdown.connect(_on_worker_exit, weak=False)
worker_shutdown.connect(_on_worker_exit, weak=False)


def register_task[**P, R](
    name: str,
    *,
    autoretry_for: tuple[type[BaseException], ...] = (),
    max_retries: int | None = None,
    soft_time_limit: float | None = None,
    time_limit: float | None = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """注册 Celery 任务并原样返回函数。

    celery 没有类型，直接把 shared_task 当装饰器会让函数失去类型、只能加 ignore；
    这里只用它登记，函数本身保持原样，测试里也能直接调用。按名投递用 CeleryTaskQueue。
    任务类统一是 BaseTask：acks_late、指数退避重试。超时不传时用 celery_app 里的全局值。
    """
    given = {
        "autoretry_for": autoretry_for or None,
        "max_retries": max_retries,
        "soft_time_limit": soft_time_limit,
        "time_limit": time_limit,
    }
    options: dict[str, Any] = {"name": name, "base": BaseTask}
    options.update({key: value for key, value in given.items() if value is not None})

    def decorator(fn: Callable[P, R]) -> Callable[P, R]:
        shared_task(**options)(fn)
        return fn

    return decorator


class CeleryTaskQueue:
    """按任务名投递，不 import 任务函数；进哪个队列由 celery_app 的 task_routes 决定。

    send_task 是同步网络调用，broker 不通时会卡几秒：放到线程里执行，不堵事件循环。
    投递失败只记日志、返回 False，不抛错：数据库是事实来源，巡检会补投。
    """

    def __init__(self, app: Any | None = None) -> None:
        self._app = app

    async def send(
        self,
        name: str,
        args: Sequence[str | int] = (),
        *,
        kwargs: Mapping[str, str | int | bool] | None = None,
        countdown: float | None = None,
    ) -> bool:
        target = self._app if self._app is not None else current_app

        def _send() -> None:
            target.send_task(name, args=list(args), kwargs=dict(kwargs or {}), countdown=countdown)

        try:
            await anyio.to_thread.run_sync(_send)
        except Exception:
            logger.warning("任务投递失败: %s", name, exc_info=True)
            return False
        return True
