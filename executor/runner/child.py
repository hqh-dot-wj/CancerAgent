"""子进程入口（5.4）：python -I -B -X int_max_str_digits=4300 -m runner.child <任务fd> <结果fd>

1. 读任务，关掉任务描述符；把结果通道挪到 RESULT_FD（3）；
2. 设 rlimit，装 seccomp（拒绝 execve、execveat）。设不上就在结果通道上报 setup_failed，
   不跑用户代码；
3. 导入 /workspace/main.py 或者包里的模块，调入口（usercode.py）；
4. 把消息写进 RESULT_FD 后直接 _exit：不跑用户注册的 atexit，也不等用户起的线程。
用户代码 fork 出来的进程也会走到第 4 步：只有最初的那个进程写消息，别的静默退出。
脚本不走 3、4：隔离设好就在结果通道上报 started 并关掉它，再跑脚本（script.py），
由解释器照常收尾，结果看进程的退出码。
stdin 是 /dev/null，stdout 改成按行缓冲，被杀时已经打印的行不丢。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys

from runner import usercode
from runner.channel import (
    STATUS_SETUP_FAILED,
    STATUS_STARTED,
    ChildJob,
    SetupError,
    write_all,
)
from runner.jsonsafe import dumps_compact
from runner.protocol import KIND_SCRIPT, RESULT_FD

ARGUMENT_COUNT = 2
SETUP_FAILED_EXIT = 1


def read_job(fd: int) -> ChildJob:
    """读完任务就关掉描述符。"""
    with os.fdopen(fd, "rb") as stream:
        job: ChildJob = json.loads(stream.read())
    return job


def place_result_fd(fd: int) -> None:
    if fd != RESULT_FD:
        os.dup2(fd, RESULT_FD)
        os.close(fd)


def isolate(job: ChildJob) -> None:
    """设 rlimit、装 seccomp；做不到就抛 SetupError。"""
    if sys.platform != "linux":
        raise SetupError("子进程只能在 Linux 上跑")
    from runner import limits  # 只在 Linux 上导入

    try:
        limits.apply_rlimits(job["memory_mb"], job["timeout_ms"], job["fsize_bytes"])
        limits.install_exec_filter()
    except (limits.LimitError, OSError) as exc:
        raise SetupError(str(exc)) from exc


def flush_std_streams() -> None:
    """尽力冲掉用户代码留在缓冲里的输出；用户代码可能把 sys.stdout 换成了别的东西。"""
    for stream in (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__):
        if stream is not None:
            with contextlib.suppress(Exception):
                stream.flush()


def run_script(job: ChildJob) -> None:
    from runner import script  # 只有脚本才用到

    write_all(RESULT_FD, dumps_compact({"status": STATUS_STARTED}).encode())
    os.close(RESULT_FD)
    script.run(job)


def main(argv: list[str]) -> None:
    if len(argv) != ARGUMENT_COUNT:
        raise SystemExit("用法：python -m runner.child <任务fd> <结果fd>")
    job = read_job(int(argv[0]))
    place_result_fd(int(argv[1]))
    pid = os.getpid()
    try:
        isolate(job)
    except SetupError as exc:
        message = {"status": STATUS_SETUP_FAILED, "message": str(exc)}
        write_all(RESULT_FD, dumps_compact(message).encode())
        os._exit(SETUP_FAILED_EXIT)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)
    if job["kind"] == KIND_SCRIPT:
        run_script(job)
        return
    result = usercode.run_job(job)
    flush_std_streams()
    if os.getpid() == pid:
        with contextlib.suppress(OSError):  # 用户代码关掉或占用了结果通道：没有消息，记为没有返回
            write_all(RESULT_FD, result)
    os._exit(0)


if __name__ == "__main__":
    main(sys.argv[1:])
