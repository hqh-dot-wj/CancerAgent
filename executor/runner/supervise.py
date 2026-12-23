"""运行器看管子进程（5.4）：同时读 stdout、stderr 和结果通道，按墙钟计时，超限就杀进程组。

子进程用 start_new_session 起，自成一个进程组；超时、输出超限时杀整组，
子进程退出后也杀一次整组，清掉用户代码留下的后代。之后最多再等 DRAIN_SECONDS 把管道读完：
后代自己 setsid 逃出了进程组时，管道可能一直不关，不能等 EOF。
只在 Linux 上用；导入它不需要 Linux。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import time
from dataclasses import dataclass
from typing import Any

from runner.channel import SetupError
from runner.outcome import Watch
from runner.protocol import OUTPUT_TOO_LARGE, TIMEOUT, RunnerLimits
from runner.streams import OutputBudget, StreamBuffer

READ_CHUNK = 64 * 1024
DRAIN_SECONDS = 0.5
REAP_SECONDS = 2.0  # 杀掉之后等子进程退出的时间
CHANNEL_SLACK_BYTES = 256 * 1024  # 结果通道比返回值上限多留的余量：外层的状态、错误信息
MS_PER_SECOND = 1000
INIT_PID = 1
LEFTOVER_SECONDS = 5.0  # 清掉脚本留下的进程最多用这么久
LEFTOVER_POLL_SECONDS = 0.01


@dataclass(frozen=True, slots=True)
class Spawn:
    """起子进程要的东西。job_fd、result_fd 传给子进程，起完就在运行器这边关掉。"""

    command: list[str]
    env: dict[str, str]
    cwd: str
    job_fd: int
    result_fd: int  # 结果通道的写端
    result_read_fd: int  # 结果通道的读端，运行器读


class GroupKiller:
    """杀子进程所在的进程组，记下第一次杀的原因。"""

    def __init__(self, pgid: int) -> None:
        self.pgid = pgid
        self.code: str | None = None
        self.message = ""

    def kill(self, code: str | None = None, message: str = "") -> None:
        if code is not None and self.code is None:
            self.code, self.message = code, message
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.pgid, signal.SIGKILL)


async def _pump(
    reader: asyncio.StreamReader | None, sink: StreamBuffer, budget: OutputBudget
) -> None:
    while reader is not None and (chunk := await reader.read(READ_CHUNK)):
        sink.feed(chunk)
        budget.spend(len(chunk))


async def _collect(
    reader: asyncio.StreamReader, sink: bytearray, cap: int, killer: GroupKiller
) -> None:
    """读结果通道，读到的都放进 sink：等管道读完时被取消，已读到的也不丢。"""
    while chunk := await reader.read(READ_CHUNK):
        if len(sink) + len(chunk) > cap:
            sink.clear()
            killer.kill(OUTPUT_TOO_LARGE, f"结果超过 {cap} 字节，进程组已被杀掉")
            return
        sink += chunk


async def _open_reader(fd: int) -> tuple[asyncio.StreamReader, asyncio.BaseTransport]:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=READ_CHUNK)
    pipe = os.fdopen(fd, "rb", buffering=0)
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), pipe)
    return reader, transport


async def _start(spawn: Spawn) -> asyncio.subprocess.Process:
    try:
        return await asyncio.create_subprocess_exec(
            *spawn.command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            pass_fds=(spawn.job_fd, spawn.result_fd),
            start_new_session=True,
            env=spawn.env,
            cwd=spawn.cwd,
        )
    except OSError as exc:
        raise SetupError(f"起不了子进程：{exc}") from exc
    finally:
        os.close(spawn.job_fd)
        os.close(spawn.result_fd)


async def _wait(process: asyncio.subprocess.Process, killer: GroupKiller, seconds: float) -> None:
    try:
        await asyncio.wait_for(process.wait(), seconds)
    except TimeoutError:
        killer.kill(TIMEOUT, f"超过时限 {seconds:g} 秒，进程组已被杀掉")
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), REAP_SECONDS)


async def _drain(*tasks: asyncio.Task[Any]) -> None:
    _, pending = await asyncio.wait(tasks, timeout=DRAIN_SECONDS)
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


def _exit_status(returncode: int | None) -> tuple[int | None, str | None]:
    """（退出码，信号名）：正常退出时只有退出码，被信号终止时只有信号名。"""
    if returncode is None or returncode >= 0:
        return returncode, None
    try:
        return None, signal.Signals(-returncode).name
    except ValueError:
        return None, f"SIG{-returncode}"


async def watch_child(spawn: Spawn, limits: RunnerLimits, *, slack: int = 0) -> Watch:
    """起子进程并看管到它结束，返回看到的一切。起不来时抛 SetupError。

    slack：stdout、stderr 各比预览多留的字节数，先脱敏后截断要用（streams.py）。
    """
    from runner import limits as rlimits  # 只在 Linux 上导入

    cpu_before = rlimits.children_cpu_seconds()
    reader, transport = await _open_reader(spawn.result_read_fd)
    try:
        process = await _start(spawn)
    except SetupError:
        transport.close()
        raise
    killer = GroupKiller(process.pid)
    stream_bytes = limits["stream_bytes"]
    watch = Watch(StreamBuffer(stream_bytes, slack), StreamBuffer(stream_bytes, slack))
    total = limits["stream_total_bytes"]
    budget = OutputBudget(
        total, lambda: killer.kill(OUTPUT_TOO_LARGE, f"stdout、stderr 合计超过 {total} 字节")
    )
    pumps = [
        asyncio.create_task(_pump(process.stdout, watch.stdout, budget)),
        asyncio.create_task(_pump(process.stderr, watch.stderr, budget)),
    ]
    message = bytearray()
    cap = limits["output_bytes"] + CHANNEL_SLACK_BYTES
    channel = asyncio.create_task(_collect(reader, message, cap, killer))
    await _wait(process, killer, limits["timeout_ms"] / MS_PER_SECOND)
    killer.kill()  # 子进程退出了也杀一次整组，清掉留下的后代
    await _drain(*pumps, channel)
    transport.close()
    watch.message = bytes(message)
    watch.kill_code, watch.kill_message = killer.code, killer.message
    watch.exit_code, watch.exit_signal = _exit_status(process.returncode)
    cpu_used = rlimits.children_cpu_seconds() - cpu_before
    watch.cpu_exhausted = cpu_used >= rlimits.cpu_seconds(limits["timeout_ms"])
    return watch


def _no_children() -> bool:
    """回收已经退出的后代；一个都不剩时返回 True。"""
    try:
        while os.waitpid(-1, os.WNOHANG)[0]:
            continue
    except ChildProcessError:
        return True
    return False


def stop_leftovers() -> None:
    """杀掉容器里剩下的全部进程，等它们退出：接着要读工作区，不能还有进程在改它。

    逃出进程组的后代都过继给 1 号进程，没有子进程就是都清掉了。只在自己是 1 号进程时做：
    测试在普通进程里调运行器，那时 kill(-1) 会杀到不相干的进程。
    """
    if os.getpid() != INIT_PID:
        return
    deadline = time.monotonic() + LEFTOVER_SECONDS
    while not _no_children():
        if time.monotonic() > deadline:
            raise SetupError("清不掉脚本留下的进程")
        with contextlib.suppress(ProcessLookupError):
            os.kill(-1, signal.SIGKILL)
        time.sleep(LEFTOVER_POLL_SECONDS)
