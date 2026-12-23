"""运行器（5.4）：沙箱容器的 1 号进程，镜像里的入口是 python3.13 -I -B -m runner.runner。

1. 把自己设成不可转储，忽略 SIGINT，确认本机架构装得上 seccomp 过滤；
2. 在 stdin 上等一行请求，最多 REQUEST_WAIT_SECONDS；读到请求之前不输出任何东西；
3. 把代码写进 /workspace/main.py，任务写进内存里的匿名文件，起子进程
   python -I -B -X int_max_str_digits=4300 -m runner.child（child.py）；
   带包的（store-v1.md 8.2）接着读完后面的块，把包解到 /pkg、工作区解到 /workspace（packaged.py）；
   出网的执行先在 127.0.0.1:3128 上起转发（forward.py），用户代码结束后关掉；
4. 同时读子进程的 stdout、stderr 和结果通道，计时，超限杀进程组（supervise.py）；
5. 在 stdout 上写一个结果帧，后面跟一个 \\n，回收孤儿进程后退出。错误信息、traceback 和
   stdout、stderr 的预览按请求里的 redact 名单先脱敏、后截断（redact.py）。
   脚本改了工作区的，帧后面再跟一块新的快照；工作区里的文件不脱敏。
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
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import IO

from runner import forward, outcome, packaged, supervise
from runner.bundle import BundleError
from runner.channel import CHILD_MODULE, ChildJob, SetupError, write_all
from runner.jsonsafe import dumps_compact
from runner.outcome import Verdict, Watch
from runner.packaged import Blocks, Places, Program
from runner.protocol import (
    EXIT_BAD_REQUEST,
    EXIT_FRAME,
    EXIT_IDLE,
    EXIT_SETUP_FAILED,
    KIND_SCRIPT,
    REQUEST_WAIT_SECONDS,
    RESOURCE_LIMIT,
    WORKSPACE_DIR,
    ChangeInfo,
    RunnerLimits,
    RunnerRequest,
    RunnerResult,
)
from runner.redact import Redactor
from runner.request import RequestError, RequestReader, parse_request
from runner.streams import StreamBuffer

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


@dataclass(frozen=True, slots=True)
class Reply:
    """要写到 stdout 上的：结果帧，脚本改了工作区时后面再跟一块快照。"""

    frame: RunnerResult
    snapshot: bytes = field(default=b"", repr=False)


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


def _make_tmp(workspace: str) -> str:
    """建好 /workspace/tmp，返回它的路径。"""
    tmp_dir = os.path.join(workspace, TMP_NAME)
    try:
        os.makedirs(tmp_dir, mode=TMP_MODE, exist_ok=True)
    except OSError as exc:
        raise SetupError(f"写不了工作目录 {workspace}：{exc}") from exc
    return tmp_dir


def _write_source(workspace: str, source: str) -> str:
    """把代码写进 /workspace/main.py，返回它的路径。"""
    source_path = os.path.join(workspace, SOURCE_NAME)
    try:
        with open(source_path, "w", encoding="utf-8", newline="") as stream:
            stream.write(source)
    except OSError as exc:
        raise SetupError(f"写不了工作目录 {workspace}：{exc}") from exc
    return source_path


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


def _job_file(tmp_dir: str) -> IO[bytes]:
    """放任务的匿名文件，在内存里（memfd）。

    不放在 /workspace：上一个脚本可能把它写满了，任务再占它的额度，下一个脚本就起不来，也就没法
    删文件。内核或者沙箱的运行时没有 memfd 时，退回 tmp_dir 下一个已删除的临时文件。
    """
    try:
        return os.fdopen(os.memfd_create("job", os.MFD_CLOEXEC), "w+b")
    except OSError:
        return tempfile.TemporaryFile(dir=tmp_dir)


def _job_fd(job: ChildJob, tmp_dir: str) -> int:
    """写好任务，返回读位置在开头的描述符。写不下时抛 OSError。"""
    with _job_file(tmp_dir) as stream:
        stream.write(json.dumps(job).encode("ascii"))
        stream.flush()
        fd = os.dup(stream.fileno())
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def _spawn(job: ChildJob, workspace: str, env: dict[str, str], python: str) -> supervise.Spawn:
    """写好任务，组好子进程的命令和环境；env 加在基础变量之后。准备不了时抛 OSError。"""
    tmp_dir = _make_tmp(workspace)
    job_fd = _job_fd(job, tmp_dir)
    read_fd, write_fd = os.pipe()
    command = [python, *CHILD_FLAGS, "-m", CHILD_MODULE, str(job_fd), str(write_fd)]
    return supervise.Spawn(
        command=command,
        env=child_env(workspace, tmp_dir, env),
        cwd=workspace,
        job_fd=job_fd,
        result_fd=write_fd,
        result_read_fd=read_fd,
    )


def prepare(request: RunnerRequest, workspace: str, python: str) -> supervise.Spawn:
    """不带包的执行：写好代码，组好子进程。"""
    source_path = _write_source(workspace, request["source"])
    job = _job(request, source_path, _workspace_bytes(workspace))
    return _spawn(job, workspace, request["env"], python)


def prepare_program(
    request: RunnerRequest, program: Program, places: Places, python: str
) -> supervise.Spawn:
    """带包的执行：包已经解好了，组好子进程。"""
    job = _job(request, program.script_path, _workspace_bytes(places.workspace))
    job["package_dir"] = places.package
    job["import_dir"] = program.import_dir
    job["args"] = request["args"]
    return _spawn(job, places.workspace, {**request["env"], **program.env}, python)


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


def _not_run(limits: RunnerLimits, kill_code: str | None = None, message: str = "") -> Watch:
    """没有起子进程：两路输出都是空的。"""
    streams = StreamBuffer(limits["stream_bytes"]), StreamBuffer(limits["stream_bytes"])
    return Watch(*streams, kill_code=kill_code, kill_message=message)


def _run_child(
    request: RunnerRequest,
    endpoints: forward.Endpoints,
    *,
    slack: int,
    start: Callable[[], supervise.Spawn],
) -> Watch:
    """起子进程，看管到它结束。出网的执行先占住转发的端口，占不到就不起子进程。

    任务准备不了（写不下、描述符用完）也不起子进程，报成资源超限的失败。不能没有结果帧就退出：
    那样平台分不清用户代码跑没跑过。
    """
    listener = forward.listen(endpoints) if request["egress"] else None
    try:
        try:
            spawn = start()
        except OSError as exc:
            reason = f"执行没有准备好，代码没有运行：{exc.strerror}"
            return _not_run(request["limits"], RESOURCE_LIMIT, reason)
        watching = _watch(
            spawn,
            request["limits"],
            slack=slack,
            listener=listener,
            socket_path=endpoints.socket_path,
        )
        return asyncio.run(watching)
    finally:
        if listener is not None:
            listener.close()


def execute(
    request: RunnerRequest,
    workspace: str,
    python: str = sys.executable,
    *,
    endpoints: forward.Endpoints = forward.SANDBOX,
) -> RunnerResult:
    """跑一次不带包的请求，返回结果帧。隔离、工作目录或转发设不起来时抛 SetupError。

    python 是起子进程用的解释器；它的 site-packages 里要能找到 runner 包（-I 不看 PYTHONPATH）。
    endpoints 是出网的执行的转发两端，测试换成临时的 socket 和空闲端口。
    """
    redactor = Redactor(request["redact"])
    watch = _run_child(
        request,
        endpoints,
        slack=redactor.max_bytes,
        start=lambda: prepare(request, workspace, python),
    )
    return outcome.build_frame(request["kind"], watch, request["limits"], redactor)


def _reply(
    request: RunnerRequest,
    verdict: Verdict,
    watch: Watch,
    *,
    changes: list[ChangeInfo] | None = None,
    snapshot: bytes = b"",
) -> Reply:
    redactor = Redactor(request["redact"])
    if request["kind"] != KIND_SCRIPT:
        return Reply(outcome.frame_of(verdict, watch, redactor))
    frame = outcome.script_frame(
        verdict, watch, redactor, changes=changes or [], snapshot_bytes=len(snapshot)
    )
    return Reply(frame, snapshot)


def _finish(request: RunnerRequest, watch: Watch, program: Program, workspace: str) -> Reply:
    """判定结果；脚本自己跑完的，再收一遍工作区。失败的执行不改工作区，不返回快照。"""
    verdict = outcome.judge(request["kind"], watch, request["limits"])
    if request["kind"] != KIND_SCRIPT or verdict.error is not None:
        return _reply(request, verdict, watch)
    supervise.stop_leftovers()
    try:
        changes, snapshot = packaged.capture(workspace, program.before)
    except BundleError as problem:
        rejected = outcome.rejected(problem, exit_code=verdict.exit_code)
        return _reply(request, rejected, watch)
    return _reply(request, verdict, watch, changes=changes, snapshot=snapshot)


def execute_packaged(
    request: RunnerRequest,
    blocks: Blocks,
    places: Places,
    python: str = sys.executable,
    *,
    endpoints: forward.Endpoints = forward.SANDBOX,
) -> Reply:
    """跑一次带包的请求。包或工作区不合规时不起子进程，直接返回失败的结果。"""
    _make_tmp(places.workspace)
    try:
        program = packaged.open_program(request, blocks, places)
    except BundleError as problem:
        return _reply(request, outcome.rejected(problem), _not_run(request["limits"]))
    watch = _run_child(
        request,
        endpoints,
        slack=Redactor(request["redact"]).max_bytes,
        start=lambda: prepare_program(request, program, places, python),
    )
    return _finish(request, watch, program, places.workspace)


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


def _serve(line: bytes, reader: RequestReader) -> Reply:
    request = parse_request(line)
    sizes = request["blocks"]
    if not sizes["package"]:
        return Reply(execute(request, WORKSPACE_DIR))
    blocks = Blocks(
        package=reader.block(sizes["package"]), workspace=reader.block(sizes["workspace"])
    )
    return execute_packaged(request, blocks, Places())


def main() -> int:
    """容器的 1 号进程；返回退出码。"""
    try:
        isolate_runner()
        reader = RequestReader(STDIN_FD)
        line = reader.line(REQUEST_WAIT_SECONDS)
        if line is None:
            return EXIT_IDLE
        reply = _serve(line, reader)
    except RequestError as exc:
        return _fail(EXIT_BAD_REQUEST, exc)
    except SetupError as exc:
        return _fail(EXIT_SETUP_FAILED, exc)
    write_all(STDOUT_FD, encode_frame(reply.frame))
    write_all(STDOUT_FD, reply.snapshot)
    _reap_orphans()
    return EXIT_FRAME


if __name__ == "__main__":
    sys.exit(main())
