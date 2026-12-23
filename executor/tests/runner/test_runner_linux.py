"""在 Linux 上起真的子进程（5.4）：rlimit、seccomp、按墙钟杀进程组、输出超限、不可转储。

在测试进程里直接调 runner.runner.execute；子进程用 child_python 起（python -I），rlimit 和
seccomp 都只设在子进程里，测试进程不受影响。所有探测都只针对这次起的子进程自己。

RLIMIT_NPROC 按真实 uid 计数，数的是这个 uid 在整台机器上的全部任务（线程也算），root 不受限。
要 fork 的测试先数一下当前 uid 的任务数，余量不够就跳过（CI 的宿主上同一用户可能已有很多线程）。
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import signal
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from runner import runner
from runner.protocol import (
    CODE_ERROR,
    MEMORY_LIMIT,
    OUTPUT_INVALID,
    OUTPUT_TOO_LARGE,
    RESOURCE_LIMIT,
    TIMEOUT,
)
from runner.request import RequestError, parse_request, read_request_line
from tests.runner.helpers import make_request

pytestmark = pytest.mark.linux

NPROC_LIMIT = 64
KILL_WAIT_SECONDS = 5.0
POLL_SECONDS = 0.05
EXEC_PROBE = """\
import os, sys


def main():
    try:
        os.execv(sys.executable, [sys.executable, "-c", "pass"])
    except OSError as exc:
        execv = exc.errno
    with open("/proc/self/status") as stream:
        lines = [line.split(":", 1) for line in stream.read().splitlines() if ":" in line]
    status = {key: value.strip() for key, value in lines}
    return {"execv": execv, "seccomp": status["Seccomp"], "no_new_privs": status["NoNewPrivs"]}
"""
# 起进程直到被进程数上限挡住；每个只睡一会儿。最后自己杀掉并回收，不留僵尸占着计数
PROCESS_PROBE = f"""\
import os, signal, time


def main():
    children = []
    try:
        for _ in range({NPROC_LIMIT * 2}):
            pid = os.fork()
            if pid == 0:
                time.sleep(5)
                os._exit(0)
            children.append(pid)
    finally:
        print("started", len(children))
        for pid in children:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
    return {{}}
"""
RLIMIT_PROBE = """\
import resource

NAMES = ["RLIMIT_AS", "RLIMIT_CPU", "RLIMIT_FSIZE", "RLIMIT_NOFILE", "RLIMIT_NPROC", "RLIMIT_CORE"]


def main():
    return {name: list(resource.getrlimit(getattr(resource, name))) for name in NAMES}
"""


@pytest.fixture(scope="module")
def limits() -> Any:
    from runner import limits as module  # 只在 Linux 上导入

    return module


def _execute(child_python: Path, tmp_path: Path, source: str, **request: Any) -> dict[str, Any]:
    """跑一次请求，返回结果帧。request 是 make_request 的参数。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    parsed = parse_request(json.dumps(make_request(source, **request)).encode())
    return dict(runner.execute(parsed, str(workspace), str(child_python)))


def _error(frame: dict[str, Any]) -> dict[str, Any]:
    assert frame["status"] == "failed", frame
    error = frame["error"]
    assert isinstance(error, dict)
    return error


def _status(path: Path) -> dict[str, str]:
    try:
        text = path.read_text()
    except OSError:  # 进程刚好退出了
        return {}
    return dict(line.split(":", 1) for line in text.splitlines() if ":" in line)


def _uid_tasks(uid: int) -> int:
    total = 0
    for path in Path("/proc").glob("[0-9]*/status"):
        status = _status(path)
        if status.get("Uid", "").split()[:1] == [str(uid)]:
            total += int(status.get("Threads", "1"))
    return total


def _need_tasks(count: int) -> None:
    uid = os.getuid()
    used = _uid_tasks(uid) if uid != 0 else 0
    if used + count > NPROC_LIMIT:
        pytest.skip(f"uid {uid} 已有 {used} 个任务，RLIMIT_NPROC={NPROC_LIMIT} 下起不了 {count} 个")


def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] not in {"Z", "X"}


def _wait_dead(pid: int) -> bool:
    deadline = time.monotonic() + KILL_WAIT_SECONDS
    while _alive(pid):
        if time.monotonic() > deadline:
            return False
        time.sleep(POLL_SECONDS)
    return True


# ---------------------------------------------------------------- 三种 kind


def test_code_kind(child_python: Path, tmp_path: Path) -> None:
    source = "def main(a: int, b: int = 2) -> dict:\n    print('sum')\n    return {'sum': a + b}\n"
    frame = _execute(child_python, tmp_path, source, arguments={"a": 1})
    assert frame["status"] == "succeeded", frame
    assert frame["output"] == {"sum": 3}
    assert frame["stdout"]["text"] == "sum\n"


def test_function_kind_with_ctx(child_python: Path, tmp_path: Path) -> None:
    source = (
        "async def main(city: str, *, ctx) -> dict:\n"
        "    return {'city': city, 'unit': ctx.config['unit'], 'key': ctx.idempotency_key,\n"
        "            'secret_ok': ctx.secret('api_key') == 'value-1234'}\n"
    )
    frame = _execute(
        child_python,
        tmp_path,
        source,
        kind="function",
        arguments={"city": "上海"},
        config={"unit": "c"},
        env={"API_KEY": "value-1234"},
        idempotency_key="req-9",
    )
    assert frame["output"] == {"city": "上海", "unit": "c", "key": "req-9", "secret_ok": True}


def test_analyze_kind(child_python: Path, tmp_path: Path) -> None:
    source = 'def main(city: str, days: int = 3):\n    """查天气。"""\n    raise AssertionError\n'
    frame = _execute(child_python, tmp_path, source, kind="analyze")
    assert frame["status"] == "succeeded", frame
    assert frame["output"] is None
    analysis = frame["analysis"]
    assert analysis["summary"] == "查天气。"
    assert [item["schema"] for item in analysis["parameters"]] == [
        {"type": "string"},
        {"type": "integer"},
    ]


# ---------------------------------------------------------------- 隔离与限额


def test_minimal_environment(child_python: Path, tmp_path: Path) -> None:
    source = (
        "import os, stat, tempfile\n\n\ndef main():\n"
        "    mode = stat.S_IMODE(os.stat(os.environ['TMPDIR']).st_mode)\n"
        "    return {'env': dict(os.environ), 'tmp': tempfile.gettempdir(), 'mode': mode}\n"
    )
    frame = _execute(child_python, tmp_path, source, env={"API_KEY": "value-1234"})
    env = frame["output"]["env"]
    workspace = str(tmp_path / "workspace")
    assert set(env) == {*runner.BASE_ENV, "HOME", "TMPDIR", "API_KEY"}
    assert env["HOME"] == workspace
    assert env["TMPDIR"] == frame["output"]["tmp"] == os.path.join(workspace, "tmp")
    assert env["API_KEY"] == "value-1234"
    assert frame["output"]["mode"] == runner.TMP_MODE


def test_rlimits_are_applied(child_python: Path, tmp_path: Path, limits: Any) -> None:
    frame = _execute(child_python, tmp_path, RLIMIT_PROBE, limits={"timeout_ms": 2500})
    workspace_bytes = limits.filesystem_bytes(str(tmp_path / "workspace"))
    names = {
        "RLIMIT_AS": limits.resource.RLIMIT_AS,
        "RLIMIT_CPU": limits.resource.RLIMIT_CPU,
        "RLIMIT_FSIZE": limits.resource.RLIMIT_FSIZE,
        "RLIMIT_NOFILE": limits.resource.RLIMIT_NOFILE,
        "RLIMIT_NPROC": limits.resource.RLIMIT_NPROC,
        "RLIMIT_CORE": limits.resource.RLIMIT_CORE,
    }
    wanted = limits.rlimit_values(256, 2500, workspace_bytes)
    expected = {name: list(limits._clamped(which, *wanted[which])) for name, which in names.items()}
    assert frame["output"] == expected
    assert expected["RLIMIT_AS"] == [256 * 1024 * 1024 * 80 // 100] * 2
    assert expected["RLIMIT_CPU"][0] == 4


def test_seccomp_denies_exec(child_python: Path, tmp_path: Path) -> None:
    frame = _execute(child_python, tmp_path, EXEC_PROBE)
    assert frame["output"] == {"execv": errno.EPERM, "seccomp": "2", "no_new_privs": "1"}


def test_subprocess_is_denied(child_python: Path, tmp_path: Path) -> None:
    _need_tasks(4)
    source = (
        "import subprocess, sys\n\n\ndef main():\n"
        "    subprocess.run([sys.executable, '-c', 'pass'], check=False)\n    return {}\n"
    )
    error = _error(_execute(child_python, tmp_path, source))
    assert error["code"] == CODE_ERROR
    assert error["type"] == "PermissionError"


def test_timeout_kills_the_process_group(child_python: Path, tmp_path: Path) -> None:
    _need_tasks(4)
    source = (
        "import os, time\n\n\ndef main():\n    pid = os.fork()\n    if pid == 0:\n"
        "        time.sleep(60)\n        os._exit(0)\n"
        "    with open('grandchild.pid', 'w') as stream:\n        stream.write(str(pid))\n"
        "    print('waiting')\n    time.sleep(60)\n    return {}\n"
    )
    started = time.monotonic()
    frame = _execute(child_python, tmp_path, source, limits={"timeout_ms": 1000})
    assert time.monotonic() - started < KILL_WAIT_SECONDS * 2
    assert _error(frame)["code"] == TIMEOUT
    assert frame["stdout"]["text"] == "waiting\n"
    pid = int((tmp_path / "workspace" / "grandchild.pid").read_text())
    assert _wait_dead(pid)
    with contextlib.suppress(ChildProcessError):  # 测试进程是 1 号进程时孤儿过继给它，替它回收
        os.waitpid(pid, os.WNOHANG)


def test_process_count_is_capped(child_python: Path, tmp_path: Path) -> None:
    if os.getuid() == 0:
        pytest.skip("root 不受 RLIMIT_NPROC 限制")
    frame = _execute(child_python, tmp_path, PROCESS_PROBE)
    error = _error(frame)
    assert error["code"] == RESOURCE_LIMIT
    assert error["type"] == "BlockingIOError"
    started = int(frame["stdout"]["text"].split()[1])
    assert started < NPROC_LIMIT


def test_forked_copies_do_not_write_a_second_result(child_python: Path, tmp_path: Path) -> None:
    _need_tasks(4)
    source = (
        "import os\n\n\ndef main():\n    pid = os.fork()\n    if pid == 0:\n"
        "        return {'who': 'copy'}\n    os.waitpid(pid, 0)\n    return {'who': 'original'}\n"
    )
    assert _execute(child_python, tmp_path, source)["output"] == {"who": "original"}


def test_memory_error_is_memory_limit(child_python: Path, tmp_path: Path) -> None:
    source = (
        "def main():\n    blocks = []\n    for _ in range(1024):\n"
        "        blocks.append(b'x' * (8 * 1024 * 1024))\n    return {}\n"
    )
    error = _error(_execute(child_python, tmp_path, source, limits={"memory_mb": 128}))
    assert error["code"] == MEMORY_LIMIT
    assert error["type"] == "MemoryError"


def test_cpu_limit_is_a_backstop(child_python: Path, tmp_path: Path) -> None:
    source = (
        "import resource\n\n\ndef main():\n"
        "    hard = resource.getrlimit(resource.RLIMIT_CPU)[1]\n"
        "    resource.setrlimit(resource.RLIMIT_CPU, (1, hard))\n    while True:\n        pass\n"
    )
    error = _error(_execute(child_python, tmp_path, source, limits={"timeout_ms": 20_000}))
    assert error["code"] == TIMEOUT
    assert "CPU" in error["message"]


def test_file_size_limit_is_resource_limit(child_python: Path, tmp_path: Path) -> None:
    source = (
        "import resource\n\n\ndef main():\n"
        "    hard = resource.getrlimit(resource.RLIMIT_FSIZE)[1]\n"
        "    resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024, hard))\n"
        "    with open('big.bin', 'wb') as stream:\n"
        "        stream.write(b'x' * (2 * 1024 * 1024))\n    return {}\n"
    )
    error = _error(_execute(child_python, tmp_path, source))
    assert error["code"] == RESOURCE_LIMIT
    assert "File too large" in error["message"]


def test_stream_overflow_kills_the_group(child_python: Path, tmp_path: Path) -> None:
    source = (
        "import sys\n\n\ndef main():\n    for _ in range(64):\n"
        "        sys.stdout.write('x' * 65536)\n    return {}\n"
    )
    limits = {"stream_bytes": 1024, "stream_total_bytes": 256 * 1024}
    frame = _execute(child_python, tmp_path, source, limits=limits)
    assert _error(frame)["code"] == OUTPUT_TOO_LARGE
    assert frame["stdout"]["truncated"]
    assert frame["stdout"]["text"] == "x" * 1024
    assert frame["stdout"]["total_bytes"] > limits["stream_total_bytes"]


def test_result_channel_overflow_is_output_too_large(child_python: Path, tmp_path: Path) -> None:
    source = (
        "import os\n\n\ndef main():\n    data = memoryview(b'x' * (1024 * 1024))\n"
        "    while data:\n        data = data[os.write(3, data):]\n    os._exit(0)\n"
    )
    frame = _execute(child_python, tmp_path, source, limits={"output_bytes": 1024})
    assert _error(frame)["code"] == OUTPUT_TOO_LARGE


def test_forged_result_is_rechecked(child_python: Path, tmp_path: Path) -> None:
    source = (
        "import os\n\n\ndef main():\n"
        '    os.write(3, b\'{"status":"succeeded","output":[1]}\')\n    os._exit(0)\n'
    )
    assert _error(_execute(child_python, tmp_path, source))["code"] == OUTPUT_INVALID


def test_exit_without_result(child_python: Path, tmp_path: Path) -> None:
    source = "import os\n\n\ndef main():\n    os._exit(3)\n"
    error = _error(_execute(child_python, tmp_path, source))
    assert error["code"] == CODE_ERROR
    assert "3" in error["message"]


def test_killed_by_signal(child_python: Path, tmp_path: Path) -> None:
    source = f"import os\n\n\ndef main():\n    os.kill(os.getpid(), {int(signal.SIGTERM)})\n"
    error = _error(_execute(child_python, tmp_path, source))
    assert error["code"] == CODE_ERROR
    assert "SIGTERM" in error["message"]


@pytest.fixture
def not_dumpable(limits: Any) -> Iterator[None]:
    """把测试进程设成不可转储（运行器在容器里对自己做的事），测试完恢复。"""
    if os.getuid() == 0:
        pytest.skip("root 不受 /proc 属主的限制")
    limits.set_dumpable(False)
    try:
        yield
    finally:
        limits.set_dumpable(True)


def test_child_can_list_parent_fds_while_dumpable(child_python: Path, tmp_path: Path) -> None:
    source = (
        "import os\n\n\ndef main():\n"
        "    return {'n': len(os.listdir(f'/proc/{os.getppid()}/fd'))}\n"
    )
    assert _execute(child_python, tmp_path, source)["status"] == "succeeded"


@pytest.mark.usefixtures("not_dumpable")
def test_child_cannot_read_a_non_dumpable_parent(child_python: Path, tmp_path: Path) -> None:
    source = (
        "import os\n\n\ndef attempt(action):\n    try:\n        action()\n"
        "    except OSError as exc:\n        return exc.errno\n    return 0\n\n\n"
        "def main():\n    parent = os.getppid()\n    return {\n"
        "        'fd': attempt(lambda: os.listdir(f'/proc/{parent}/fd')),\n"
        "        'environ': attempt(lambda: open(f'/proc/{parent}/environ', 'rb').read()),\n"
        "    }\n"
    )
    frame = _execute(child_python, tmp_path, source)
    assert frame["output"] == {"fd": errno.EACCES, "environ": errno.EACCES}


# ---------------------------------------------------------------- 纯函数


def test_rlimit_values(limits: Any) -> None:
    values = limits.rlimit_values(512, 1500, 64 * 1024 * 1024)
    resource = limits.resource
    assert values[resource.RLIMIT_AS] == (512 * 1024 * 1024 * 80 // 100,) * 2
    assert values[resource.RLIMIT_CPU] == (3, 4)
    assert values[resource.RLIMIT_FSIZE] == (64 * 1024 * 1024,) * 2
    assert values[resource.RLIMIT_NOFILE] == (256, 256)
    assert values[resource.RLIMIT_NPROC] == (NPROC_LIMIT, NPROC_LIMIT)
    assert values[resource.RLIMIT_CORE] == (0, 0)
    assert limits.cpu_seconds(1000) == 2
    assert limits.cpu_seconds(1001) == 3


def _run_bpf(limits: Any, program: list[tuple[int, int, int, int]], arch: int, nr: int) -> int:
    """按 classic BPF 的语义执行 exec_filter 生成的程序（只有它用到的三种指令）。"""
    data = {limits.SECCOMP_DATA_ARCH: arch, limits.SECCOMP_DATA_NR: nr}
    accumulator, pc = 0, 0
    while True:
        code, jt, jf, k = program[pc]
        if code == limits.BPF_RET_K:
            return int(k)
        if code == limits.BPF_LD_W_ABS:
            accumulator, pc = data[k], pc + 1
            continue
        taken = accumulator == k if code == limits.BPF_JEQ_K else accumulator >= k
        pc += 1 + (jt if taken else jf)


@pytest.mark.parametrize(
    ("machine", "cases"),
    [
        ("x86_64", {59: False, 322: False, 0x40000000 | 520: False, 0: True, 257: True}),
        ("aarch64", {221: False, 281: False, 222: True, 56: True}),
    ],
)
def test_exec_filter_program(limits: Any, machine: str, cases: dict[int, bool]) -> None:
    table = limits.syscall_table(machine)
    program = limits.exec_filter(table)
    deny = limits.SECCOMP_RET_ERRNO | errno.EPERM
    for nr, allowed in cases.items():
        expected = limits.SECCOMP_RET_ALLOW if allowed else deny
        assert _run_bpf(limits, program, table.audit_arch, nr) == expected, (machine, nr)
    assert _run_bpf(limits, program, 0x40000003, 0) == deny  # 别的架构（i386）一律拒绝


def test_fsize_follows_the_workspace_size(tmp_path: Path) -> None:
    stats = os.statvfs(tmp_path)
    assert runner._workspace_bytes(str(tmp_path)) == stats.f_blocks * stats.f_frsize
    missing = str(tmp_path / "missing")
    assert runner._workspace_bytes(missing) == runner.DEFAULT_FSIZE_BYTES


def test_unknown_architecture_is_refused(limits: Any) -> None:
    with pytest.raises(limits.LimitError):
        limits.syscall_table("mips")


# ---------------------------------------------------------------- 读请求


@pytest.fixture
def pipe() -> Iterator[tuple[int, int]]:
    read_fd, write_fd = os.pipe()
    yield read_fd, write_fd
    for fd in (read_fd, write_fd):
        with contextlib.suppress(OSError):  # 测试里已经关了
            os.close(fd)


def test_reads_one_line(pipe: tuple[int, int]) -> None:
    os.write(pipe[1], b'{"a": 1}\nrest')
    assert read_request_line(pipe[0], 1.0) == b'{"a": 1}'


def test_eof_before_any_data_is_idle(pipe: tuple[int, int]) -> None:
    os.close(pipe[1])
    assert read_request_line(pipe[0], 1.0) is None


def test_no_data_until_the_deadline_is_idle(pipe: tuple[int, int]) -> None:
    assert read_request_line(pipe[0], POLL_SECONDS) is None


def test_partial_line_then_eof_is_rejected(pipe: tuple[int, int]) -> None:
    os.write(pipe[1], b'{"a": 1}')
    os.close(pipe[1])
    with pytest.raises(RequestError):
        read_request_line(pipe[0], 1.0)


def test_line_limit_includes_the_newline(pipe: tuple[int, int]) -> None:
    os.write(pipe[1], b"1234567\n")
    assert read_request_line(pipe[0], 1.0, max_bytes=8) == b"1234567"
    os.write(pipe[1], b"12345678\n")
    with pytest.raises(RequestError, match="超过 8 字节"):
        read_request_line(pipe[0], 1.0, max_bytes=8)


def test_does_not_wait_for_eof_after_the_line(pipe: tuple[int, int]) -> None:
    os.write(pipe[1], b"{}\n")  # 写端不关：executor 不半关 stdin
    started = time.monotonic()
    assert read_request_line(pipe[0], KILL_WAIT_SECONDS) == b"{}"
    assert time.monotonic() - started < 1
