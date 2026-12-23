"""executor 被 kill -9 后重启：上一个进程留下的容器在启动时删掉；正常停机时删掉全部（5.6）。

起两次真的 executor 进程（python -m app.serve），连真 Docker。默认不跑：-m sandbox。
"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import sys
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from tests.sandbox_support import cleanup_driver, our_container_ids

pytestmark = pytest.mark.sandbox

EXECUTOR_DIR = Path(__file__).resolve().parents[1]
READY_TIMEOUT_S = 90.0
STOP_TIMEOUT_S = 45.0
POLL_S = 0.2
LOG_TAIL_CHARS = 4000


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def _env(image: str, port: int) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "EXECUTOR_APP_ENV": "dev",
            "EXECUTOR_SANDBOX_DRIVER": "docker",
            "EXECUTOR_SANDBOX_RUNTIME": "runc",
            "EXECUTOR_RUNTIME_IMAGE": image,
            "EXECUTOR_REQUIRE_MTLS": "false",
            "EXECUTOR_EXTRA_LABELS": "agentplatform.test=x1",
            "EXECUTOR_WARM_POOL_SIZE": "1",
            "EXECUTOR_MEMORY_TIERS_MB": "256",
            "EXECUTOR_HOST": "127.0.0.1",
            "EXECUTOR_PORT": str(port),
        }
    )
    return env


async def _start(env: dict[str, str], log_path: Path) -> asyncio.subprocess.Process:
    with log_path.open("wb") as log:
        return await asyncio.create_subprocess_exec(
            sys.executable, "-m", "app.serve", env=env, cwd=EXECUTOR_DIR, stdout=log, stderr=log
        )


async def _readyz(session: aiohttp.ClientSession, port: int) -> tuple[int, dict[str, Any]]:
    try:
        async with session.get(f"http://127.0.0.1:{port}/readyz") as resp:
            return resp.status, await resp.json()
    except aiohttp.ClientError:
        return 0, {}


async def _wait_full(port: int, log_path: Path) -> None:
    """等到就绪、池里有一个空闲容器。超时就带上 executor 的日志报错。"""
    async with aiohttp.ClientSession() as session:
        try:
            async with asyncio.timeout(READY_TIMEOUT_S):
                while True:
                    status, body = await _readyz(session, port)
                    if status == 200 and [pool["idle"] for pool in body["pools"]] == [1]:
                        return
                    await asyncio.sleep(POLL_S)
        except TimeoutError:
            text = await asyncio.to_thread(log_path.read_text, encoding="utf-8", errors="replace")
            raise AssertionError(f"executor 没有就绪：\n{text[-LOG_TAIL_CHARS:]}") from None


async def test_kill_9_leftovers_are_removed_on_restart(runtime_image: str, tmp_path: Path) -> None:
    port = _free_port()
    env = _env(runtime_image, port)
    processes: list[asyncio.subprocess.Process] = []
    async with cleanup_driver() as driver:
        try:
            first = await _start(env, tmp_path / "first.log")
            processes.append(first)
            await _wait_full(port, tmp_path / "first.log")
            leftovers = await our_container_ids(driver)
            assert len(leftovers) == 1
            first.kill()  # kill -9：来不及收尾
            await first.wait()
            assert leftovers <= await our_container_ids(driver)

            second = await _start(env, tmp_path / "second.log")
            processes.append(second)
            await _wait_full(port, tmp_path / "second.log")
            current = await our_container_ids(driver)
            assert leftovers.isdisjoint(current)
            assert len(current) == 1

            second.terminate()  # 正常停机：关池时删掉全部
            async with asyncio.timeout(STOP_TIMEOUT_S):
                code = await second.wait()
            assert code in (0, -signal.SIGTERM)
            assert await our_container_ids(driver) == set()
        finally:
            for process in processes:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
