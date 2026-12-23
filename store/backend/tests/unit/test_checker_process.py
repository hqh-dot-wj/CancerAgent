"""子进程的收拾和限额（docs/design/store-v1.md 4.6）：超时、输出太大都杀干净，不等它自己停。"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest

from app.checker import process
from app.checker.process import STDERR_KEEP_BYTES, OutputTooLargeError, run_command
from tests.support.checks import python_command, run_python

pytestmark = pytest.mark.unit

# 孩子每 20 毫秒往文件里写一个字节
_CHILD = """
import sys, time

while True:
    open(sys.argv[1], "a").write(".")
    time.sleep(0.02)
"""
# 起一个孩子，等它有了心跳就输出一大段，然后等着不退出
_PARENT = """
import os, subprocess, sys, time

subprocess.Popen([sys.executable, "-c", *sys.argv[1:]])
while not os.path.exists(sys.argv[2]):
    time.sleep(0.02)
print("x" * 100_000, flush=True)
time.sleep(60)
"""
linux_only = pytest.mark.skipif(sys.platform != "linux", reason="限额只在 Linux 上设")


def test_result_carries_exit_code_output_and_the_end_of_the_log(tmp_path: Path) -> None:
    source = """
import sys

sys.stdout.write(sys.stdin.read().upper())
sys.stderr.write("x" * 100_000 + "end")
sys.exit(3)
"""
    done = run_python(source, home=tmp_path, stdin=b"abc")
    assert (done.exit_code, done.stdout) == (3, b"ABC")
    assert done.stderr.endswith("end")
    assert len(done.stderr) <= STDERR_KEEP_BYTES


def test_process_that_ignores_its_input_is_fine(tmp_path: Path) -> None:
    done = run_python("print(1)", home=tmp_path, stdin=b"x" * 4_000_000)
    assert (done.exit_code, done.stdout.strip()) == (0, b"1")


def test_too_much_output_stops_the_process(tmp_path: Path) -> None:
    with pytest.raises(OutputTooLargeError):
        run_python("while True:\n    print('x' * 1000)\n", home=tmp_path, output_limit=1024)


@pytest.mark.security
def test_giving_up_kills_the_whole_process_tree(tmp_path: Path) -> None:
    """输出太大、超时、取消走的是同一段收尾。孩子的心跳停了，说明它也被杀掉了。"""
    heartbeat = tmp_path / "heartbeat"
    arguments = (_CHILD, str(heartbeat))
    with pytest.raises(OutputTooLargeError):
        run_python(_PARENT, *arguments, home=tmp_path, own_group=True, output_limit=1024)
    stopped_at = heartbeat.stat().st_size
    time.sleep(0.3)
    assert heartbeat.stat().st_size == stopped_at


@pytest.mark.security
def test_cleanup_is_finished_even_when_cancelled_halfway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """输出太大，正在杀进程的时候又到了时限：先杀完，再抛取消。"""
    real_kill = process._kill
    exit_codes: list[int | None] = []

    async def run() -> None:
        current = asyncio.current_task()
        assert current is not None

        async def kill(target: asyncio.subprocess.Process, *, group: bool) -> None:
            current.cancel()
            await asyncio.sleep(0)
            await real_kill(target, group=group)
            exit_codes.append(target.returncode)

        monkeypatch.setattr(process, "_kill", kill)
        source = "while True:\n    print('x' * 1000)\n"
        await run_command(python_command(source, home=tmp_path, output_limit=1024))

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run())
    assert len(exit_codes) == 1
    assert exit_codes[0] is not None


@linux_only
@pytest.mark.security
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("bytearray(2 << 30)", "MemoryError"),
        ("open('big', 'wb').write(bytes(65 << 20))", "File too large"),
        ("import resource; resource.setrlimit(resource.RLIMIT_CPU, (99, 99))", "not allowed"),
    ],
    ids=["memory", "file-size", "cannot-be-raised"],
)
def test_limits_apply_and_cannot_be_raised(source: str, expected: str, tmp_path: Path) -> None:
    setup = f"""
import os, signal
from app.checker.limits import apply_limits

apply_limits(10)
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
os.chdir({str(tmp_path)!r})
"""
    done = run_python(setup + source, home=tmp_path)
    assert done.exit_code == 1
    assert expected in done.stderr


@linux_only
@pytest.mark.security
def test_cpu_limit_stops_a_busy_loop(tmp_path: Path) -> None:
    source = "from app.checker.limits import apply_limits\napply_limits(1)\nwhile True: pass\n"
    assert run_python(source, home=tmp_path).exit_code < 0
