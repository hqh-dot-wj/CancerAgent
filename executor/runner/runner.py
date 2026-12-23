"""运行器（5.4）：沙箱容器的 1 号进程，镜像里的入口是 python3.13 -I -B -m runner.runner。

1. 把自己设成不可转储，忽略 SIGINT，确认本机架构装得上 seccomp 过滤；
2. 在 stdin 上等一行请求，最多 REQUEST_WAIT_SECONDS；读到请求之前不输出任何东西；
3. 把代码写进 /workspace/main.py，任务写进一个已删除的临时文件，起子进程
   python -I -B -X int_max_str_digits=4300 -m runner.child（child.py）；
   出网的执行先在 127.0.0.1:3128 上起转发（forward.py），用户代码结束后关掉；
4. 同时读子进程的 stdout、stderr 和结果通道，计时，超限杀进程组（supervise.py）；
5. 在 stdout 上写一个结果帧，后面跟一个 \\n，回收孤儿进程后退出。错误信息、traceback 和
   stdout、stderr 的预览按请求里的 redact 名单先脱敏、后截断（redact.py）。
stderr 只放运行器自己的诊断；退出码见 protocol 的 EXIT_*，只有 EXIT_FRAME 写了帧。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import socket
import sys
import tempfile

from runner import forward, outcome, supervise
from runner.channel import CHILD_MODULE, ChildJob, SetupError, write_all
from runner.jsonsafe import dumps_compact
from runner.outcome import Watch
from runner.protocol import (
    EXIT_BAD_REQUEST,
    EXIT_FRAME,
    EXIT_IDLE,
    EXIT_SETUP_FAILED,
    REQUEST_WAIT_SECONDS,
    WORKSPACE_DIR,
    RunnerLimits,
    RunnerRequest,
    RunnerResult,
)
from runner.redact import Redactor
from runner.request import RequestError, parse_request, read_request_line

STDIN_FD = 0
STDOUT_FD = 1
STDERR_FD = 2
SOURCE_NAME = "main.py"
TMP_NAME = "tmp"
TMP_MODE = 0o700
CHILD_FLAGS = ("-I", "-B", "-X", "int_max_str_digits=4300")
# 子进程环境里只有这些基础变量，加上 HOME、TMPDIR 和请求里的 env；运行器自己的环境不往下传
BASE_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "PYTHONDONTWRITEBYTECODE": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "OMP_NUM_THREADS": "1",
}
DEFAULT_FSIZE_BYTES = 64 * 1024 * 1024  # 读不出 /workspace 的大小时 RLIMIT_FSIZE 用它


def child_env(workspace: str, tmp_dir: str, extra: dict[str, str]) -> dict[str, str]:
    """子进程的环境。请求里 env 的名字已经校验过，盖不住基础变量。"""
    return {"HOME": workspace, "TMPDIR": tmp_dir, **BASE_ENV, **extra}


def _workspace_bytes(workspace: str) -> int:
    """/workspace 的实际大小，即 tmpfs 的 size（和 EXECUTOR_WORKSPACE_MB 一致）。

    拿不到或者为 0 时用 DEFAULT_FSIZE_BYTES。
    """
    from runner import limits  # 只在 Linux 上导入

    try:
        size = limits.filesystem_bytes(workspace)
    except OSError:
        return DEFAULT_FSIZE_BYTES
    return size if size > 0 else DEFAULT_FSIZE_BYTES


def _write_source(workspace: str, source: str) -> tuple[str, str]:
    """建好 /workspace/tmp，把代码写进 /workspace/main.py；返回（代码路径，临时目录）。"""
    tmp_dir = os.path.join(workspace, TMP_NAME)
    source_path = os.path.join(workspace, SOURCE_NAME)
    try:
        os.makedirs(tmp_dir, mode=TMP_MODE, exist_ok=True)
        with open(source_path, "w", encoding="utf-8", newline="") as stream:
            stream.write(source)
    except OSError as exc:
        raise SetupError(f"写不了工作目录 {workspace}：{exc}") from exc
    return source_path, tmp_dir


def _job(request: RunnerRequest, source_path: str, fsize_bytes: int) -> ChildJob:
    limits = request["limits"]
    return {
        "kind": request["kind"],
        "entry": request["entry"],
        "source_path": source_path,
        "arguments": request["arguments"],
        "config": request["config"],
        "idempotency_key": request["idempotency_key"],
        "timeout_ms": limits["timeout_ms"],
        "memory_mb": limits["memory_mb"],
        "output_bytes": limits["output_bytes"],
        "fsize_bytes": fsize_bytes,
        "redact": request["redact"],
    }


def _job_fd(job: ChildJob, tmp_dir: str) -> int:
    """把任务写进一个已删除的临时文件，返回读位置在开头的描述符。"""
    with tempfile.TemporaryFile(dir=tmp_dir) as stream:
        stream.write(json.dumps(job).encode("ascii"))
        stream.flush()
        fd = os.dup(stream.fileno())
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def prepare(request: RunnerRequest, workspace: str, python: str) -> supervise.Spawn:
    """写好代码和任务，组好子进程的命令和环境。"""
    source_path, tmp_dir = _write_source(workspace, request["source"])
    job = _job(request, source_path, _workspace_bytes(workspace))
    job_fd = _job_fd(job, tmp_dir)
    read_fd, write_fd = os.pipe()
    command = [python, *CHILD_FLAGS, "-m", CHILD_MODULE, str(job_fd), str(write_fd)]
    return supervise.Spawn(
        command=command,
        env=child_env(workspace, tmp_dir, request["env"]),
        cwd=workspace,
        job_fd=job_fd,
        result_fd=write_fd,
        result_read_fd=read_fd,
    )


async def _watch(
    spawn: supervise.Spawn,
    limits: RunnerLimits,
    *,
    slack: int,
    listener: socket.socket | None,
    socket_path: str,
) -> Watch:
    """看管子进程。出网的执行（listener 不为 None）只在子进程运行期间转发。"""
    async with forward.forwarding(listener, socket_path):
        return await supervise.watch_child(spawn, limits, slack=slack)


def execute(
    request: RunnerRequest,
    workspace: str,
    python: str = sys.executable,
    *,
    endpoints: forward.Endpoints = forward.SANDBOX,
) -> RunnerResult:
    """跑一次请求，返回结果帧。隔离、工作目录或转发设不起来时抛 SetupError。

    python 是起子进程用的解释器；它的 site-packages 里要能找到 runner 包（-I 不看 PYTHONPATH）。
    endpoints 是出网的执行的转发两端，测试换成临时的 socket 和空闲端口。
    """
    redactor = Redactor(request["redact"])
    listener = forward.listen(endpoints) if request["egress"] else None
    try:
        spawn = prepare(request, workspace, python)
        watching = _watch(
            spawn,
            request["limits"],
            slack=redactor.max_bytes,
            listener=listener,
            socket_path=endpoints.socket_path,
        )
        watch = asyncio.run(watching)
    finally:
        if listener is not None:
            listener.close()
    return outcome.build_frame(request["kind"], watch, request["limits"], redactor)


def encode_frame(frame: RunnerResult) -> bytes:
    return (dumps_compact(frame) + "\n").encode("utf-8", "replace")


def isolate_runner() -> None:
    """1 号进程自己的隔离：不可转储，忽略 SIGINT；确认本机架构装得上 seccomp 过滤。"""
    if sys.platform != "linux":
        raise SetupError("运行器只能在 Linux 上跑")
    from runner import limits  # 只在 Linux 上导入

    try:
        limits.syscall_table()
        limits.set_dumpable(False)
    except (limits.LimitError, OSError) as exc:
        raise SetupError(str(exc)) from exc
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _reap_orphans() -> None:
    """回收过继给 1 号进程、已经退出的后代。"""
    with contextlib.suppress(ChildProcessError):
        while os.waitpid(-1, os.WNOHANG)[0]:
            continue


def _fail(code: int, exc: Exception) -> int:
    write_all(STDERR_FD, f"runner: {exc}\n".encode("utf-8", "replace"))
    return code


def main() -> int:
    """容器的 1 号进程；返回退出码。"""
    try:
        isolate_runner()
        line = read_request_line(STDIN_FD, REQUEST_WAIT_SECONDS)
        if line is None:
            return EXIT_IDLE
        frame = execute(parse_request(line), WORKSPACE_DIR)
    except RequestError as exc:
        return _fail(EXIT_BAD_REQUEST, exc)
    except SetupError as exc:
        return _fail(EXIT_SETUP_FAILED, exc)
    write_all(STDOUT_FD, encode_frame(frame))
    _reap_orphans()
    return EXIT_FRAME


if __name__ == "__main__":
    sys.exit(main())
