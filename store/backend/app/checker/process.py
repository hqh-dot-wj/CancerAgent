"""起一个子进程：限输出大小，跑完、出错或者被取消时都把它收拾干净。

超时不在这里管：调用方用 asyncio.timeout 包住，到点会取消，finally 里杀进程。

own_group 为真时，子进程自成一个进程组，结束时整组杀掉。检查进程用它；检查进程起的外部扫描器留在
同一个组里，所以检查进程一结束，扫描器和它们的子进程也都没了。
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from collections.abc import Coroutine, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

READ_CHUNK_BYTES = 64 * 1024
STDERR_KEEP_BYTES = 8 * 1024
DRAIN_SECONDS = 1
# 只把跑程序要用的变量传下去：代理、令牌、数据库地址一类的都不带
_INHERITED = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "PATHEXT", "COMSPEC")


class OutputTooLargeError(Exception):
    """标准输出超过上限。"""


@dataclass(frozen=True, slots=True)
class Command:
    argv: tuple[str, ...]
    cwd: Path
    env: Mapping[str, str]
    output_limit: int
    stdin: bytes = b""
    own_group: bool = False


@dataclass(frozen=True, slots=True)
class Completed:
    """stderr 只留最后一段，用来记日志，不写进报告。"""

    exit_code: int
    stdout: bytes
    stderr: str


def clean_env(home: Path) -> dict[str, str]:
    """家目录和临时目录都指到 home，用完随它一起删。"""
    kept = {name: os.environ[name] for name in _INHERITED if name in os.environ}
    places = dict.fromkeys(("HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP"), str(home))
    return kept | places | {"LANG": "C.UTF-8", "PYTHONUTF8": "1"}


async def _feed(stream: asyncio.StreamWriter, data: bytes) -> None:
    try:
        # 进程可能没读完就退了，由退出码说明原因
        with suppress(BrokenPipeError, ConnectionResetError):
            stream.write(data)
            await stream.drain()
    finally:
        stream.close()


async def _read_all(stream: asyncio.StreamReader, limit: int) -> bytes:
    received = bytearray()
    while chunk := await stream.read(READ_CHUNK_BYTES):
        received += chunk
        if len(received) > limit:
            raise OutputTooLargeError
    return bytes(received)


async def _discard(stream: asyncio.StreamReader) -> None:
    while await stream.read(READ_CHUNK_BYTES):
        pass


async def _read_tail(stream: asyncio.StreamReader) -> str:
    """要一直读到头，不然进程写满管道会卡住。"""
    tail = b""
    while chunk := await stream.read(READ_CHUNK_BYTES):
        tail = (tail + chunk)[-STDERR_KEEP_BYTES:]
    return tail.decode("utf-8", errors="replace").strip()


async def _kill(process: asyncio.subprocess.Process, *, group: bool) -> None:
    if sys.platform == "win32":
        # 只在开发机上用：按父子关系杀掉整棵树
        if process.returncode is None:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/T",
                "/F",
                "/PID",
                str(process.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
    elif group:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    with suppress(ProcessLookupError):
        process.kill()
    await process.wait()


async def _clean_up(
    process: asyncio.subprocess.Process, rest: asyncio.Future[Any], *, group: bool
) -> None:
    await _kill(process, group=group)
    # 读到头，管道才会关掉。它的子进程可能还占着管道，所以只等一会儿
    with suppress(TimeoutError):
        await asyncio.wait_for(rest, DRAIN_SECONDS)


async def _uninterrupted(work: Coroutine[Any, Any, None]) -> None:
    """做完才返回。收尾做到一半又被取消（比如正好到了时限），也等做完再抛。"""
    task = asyncio.create_task(work)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def run_command(command: Command) -> Completed:
    """标准输出超过上限时抛 OutputTooLargeError；退出码不为 0 不算异常，由调用方判断。"""
    process = await asyncio.create_subprocess_exec(
        *command.argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(command.cwd),
        env=dict(command.env),
        start_new_session=command.own_group,
    )
    if process.stdin is None or process.stdout is None or process.stderr is None:
        raise RuntimeError("子进程的管道没有建好")
    feeding = asyncio.create_task(_feed(process.stdin, command.stdin))
    reading = asyncio.create_task(_read_tail(process.stderr))
    try:
        stdout = await _read_all(process.stdout, command.output_limit)
        exit_code = await process.wait()
        return Completed(exit_code, stdout, await reading)
    finally:
        feeding.cancel()
        rest = asyncio.gather(feeding, reading, _discard(process.stdout), return_exceptions=True)
        await _uninterrupted(_clean_up(process, rest, group=command.own_group))
