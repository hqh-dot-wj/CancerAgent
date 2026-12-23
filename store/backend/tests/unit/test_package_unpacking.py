"""看文件、看改动要在内存里解包：同时只解几份（app/packages/files.py）。"""

from __future__ import annotations

import asyncio
import threading

import pytest

from app.packages import files
from app.packages.files import unpack

pytestmark = pytest.mark.unit
REQUESTS = 10
DEADLINE_SECONDS = 10


async def test_only_a_few_packages_are_unpacked_at_once() -> None:
    slots = files._UNPACKING
    started: list[int] = []
    full = threading.Barrier(int(slots.total_tokens) + 1)
    release = threading.Event()

    def work(number: int) -> int:
        started.append(number)
        if not release.is_set():
            full.wait(DEADLINE_SECONDS)
            release.wait(DEADLINE_SECONDS)
        return number

    requests = [asyncio.create_task(unpack(work, number)) for number in range(REQUESTS)]
    await asyncio.to_thread(full.wait, DEADLINE_SECONDS)
    # 别的都在排队，没有占着线程
    assert len(started) == slots.total_tokens
    assert slots.statistics().tasks_waiting == REQUESTS - len(started)
    release.set()
    assert await asyncio.gather(*requests) == list(range(REQUESTS))
