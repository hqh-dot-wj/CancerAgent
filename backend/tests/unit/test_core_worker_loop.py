"""worker 常驻事件循环：两个线程同时要用时排队，不报「循环已在运行」。

Windows 开发环境下 Celery 没有事件中枢，带 countdown 的任务由定时线程直接执行，
会和主线程上的任务撞在同一个循环上。
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from app.core.worker_runtime import run_in_worker_loop

pytestmark = pytest.mark.unit

_WAIT_SECONDS = 5
# 先跑的任务在循环里多停一会儿，保证第二个线程进来时循环还在运行
_HOLD_SECONDS = 0.2


def test_second_thread_waits_for_the_loop_instead_of_failing() -> None:
    running = threading.Event()
    results: list[str] = []
    errors: list[BaseException] = []

    async def slow() -> str:
        running.set()
        await asyncio.sleep(_HOLD_SECONDS)
        return "slow"

    async def fast() -> str:
        return "fast"

    def timer_thread() -> None:
        try:
            results.append(run_in_worker_loop(slow))
        except BaseException as exc:  # 线程里的异常要带回主线程断言
            errors.append(exc)

    worker = threading.Thread(target=timer_thread)
    worker.start()
    assert running.wait(_WAIT_SECONDS)

    results.append(run_in_worker_loop(fast))
    worker.join(_WAIT_SECONDS)

    assert errors == []
    assert results == ["slow", "fast"]
