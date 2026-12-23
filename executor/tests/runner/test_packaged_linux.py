"""在 Linux 上用真的子进程跑函数包和技能脚本（store-v1.md 8.2）：隔离、参数、环境、退出码、工作区。

和 test_runner_linux.py 一样在测试进程里直接调运行器，子进程用 child_python 起；/pkg 和 /workspace
换成临时目录。测试进程不是 1 号进程，所以清理残留进程那一步在 test_packaged_sandbox.py 里测。
测试包里的顶层模块不叫 app：child_python 的 .pth 指向 executor/，那里也有一个 app。
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from runner import snapshot
from runner.packaged import Blocks, Places
from runner.protocol import (
    CODE_ERROR,
    OUTPUT_TOO_LARGE,
    RESOURCE_LIMIT,
    TIMEOUT,
    WORKSPACE_TOO_LARGE,
)
from runner.request import RequestError, RequestReader, parse_request
from runner.runner import Reply, execute_packaged
from tests.package_support import (
    SKILL,
    Content,
    build_snapshot,
    function_package,
    noise,
    read_snapshot,
    skill_package,
)
from tests.redaction_support import SECRET
from tests.runner.helpers import make_limits, make_request

pytestmark = pytest.mark.linux

Run = Callable[..., Reply]

# 每个标准库模块都在包里放一个同名的文件，再逐个 import，看拿到的是谁的
STDLIB = sorted(sys.stdlib_module_names)
NEIGHBOURS: dict[str, Content] = {f"{name}.py": "WHO = 'mine'\n" for name in STDLIB}
WHO_IS_WHO = f"""\
def who(name):
    try:
        return getattr(__import__(name), "WHO", "stdlib")
    except ImportError:
        return "broken"


def run():
    return {{name: who(name) for name in {STDLIB}}}


if __name__ == "__main__":
    for item in run().items():
        print(*item)
"""
# 冻结的 runpy 要导入 importlib.machinery，直接跑时被同名的 importlib.py 弄坏了。
# 运行器是用 runpy 启动的，早就载入好了，所以还能用
STILL_WORKS = {"runpy": "stdlib"}


@pytest.fixture
def run(child_python: Path, tmp_path: Path) -> Run:
    """跑一次带包的请求；每次换一套新的 /pkg 和 /workspace，和换一个容器一样。"""
    count = 0

    def _run(package: bytes, workspace: bytes = b"", **fields: Any) -> Reply:
        nonlocal count
        count += 1
        base = tmp_path / f"run-{count}"
        places = Places(workspace=str(base / "workspace"), package=str(base / "pkg"))
        for path in (places.workspace, places.package):
            os.makedirs(path)
        limits = make_limits(**fields.pop("limits", {}))
        blocks = {"package": len(package), "workspace": len(workspace)}
        request = {**make_request(""), "blocks": blocks, "limits": limits, **fields}
        parsed = parse_request(json.dumps(request).encode())
        return execute_packaged(parsed, Blocks(package, workspace), places, str(child_python))

    return _run


def _script(run: Run, source: Content, workspace: bytes = b"", **fields: Any) -> Reply:
    base = {"kind": "script", "entry": "", "script": "scripts/run.py"}
    return run(skill_package({"run.py": source}), workspace, **{**base, **fields})


def _who(text: str) -> dict[str, str]:
    return {name: who for name, who in (line.split() for line in text.splitlines())}


@pytest.fixture
async def run_directly(child_python: Path, tmp_path: Path) -> dict[str, str]:
    """不经过运行器，直接用 python 跑 WHO_IS_WHO：模块名 → 拿到的是谁的。"""
    folder = tmp_path / "direct"
    folder.mkdir()
    for name, text in {"run.py": WHO_IS_WHO, **NEIGHBOURS}.items():
        (folder / name).write_text(str(text), encoding="utf-8")
    command = [str(child_python), "-B", "-E", "-s", str(folder / "run.py")]
    process = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.PIPE)
    stdout, _ = await process.communicate()
    assert process.returncode == 0
    found = _who(stdout.decode())
    assert {name for name, who in found.items() if who == "broken"} == set(STILL_WORKS)
    assert {"mine", "stdlib"} <= set(found.values())
    return found


def _output(reply: Reply) -> Any:
    assert reply.frame["status"] == "succeeded", reply.frame
    return json.loads(reply.frame["stdout"]["text"])


def _error_code(reply: Reply) -> str:
    assert reply.frame["status"] == "failed", reply.frame
    assert reply.frame["error"] is not None
    assert reply.snapshot == b""
    assert reply.frame.get("changes", []) == []
    return reply.frame["error"]["code"]


# ---------------------------------------------------------------- 函数包


def test_function_package(run: Run) -> None:
    sources = {
        "demo/main.py": (
            "import os\n\nfrom demo import words\n\n\n"
            "def run(text):\n    return {'n': words.count(text), 'cwd': os.getcwd()}\n"
        ),
        "demo/words.py": "def count(text):\n    return len(text.split())\n",
    }
    package = function_package(sources)
    reply = run(package, kind="function", entry="demo.main:run", arguments={"text": "a b"})
    output = reply.frame["output"]
    assert output is not None
    assert output["n"] == 2
    assert str(output["cwd"]).endswith("/workspace")
    assert reply.snapshot == b""


def test_function_package_failure(run: Run) -> None:
    package = function_package({"demo/main.py": "def run():\n    return 1 / 0\n"})
    reply = run(package, kind="function", entry="demo.main:run")
    assert _error_code(reply) == CODE_ERROR
    assert reply.frame["error"] is not None
    text = reply.frame["error"]["traceback"]
    assert text.startswith("Traceback (most recent call last):\n")
    assert 'File "src/demo/main.py", line 2, in run' in text
    assert text.count("File ") == 1


# ---------------------------------------------------------------- 脚本


def test_script_environment(run: Run) -> None:
    source = """\
import json, os, sys

names = ["HOME", "TMPDIR", "API_KEY", "PLATFORM"]
print(json.dumps({
    "argv": sys.argv,
    "cwd": os.getcwd(),
    "first": sys.path[0],
    "env": {name: os.environ.get(name) for name in names},
    "own": {k: v for k, v in os.environ.items() if k.startswith("AGENTPKG_")},
    "tmp": os.path.isdir(os.environ["TMPDIR"]),
}))
"""
    env = {"API_KEY": SECRET, "PLATFORM": "demo", "AGENTPKG_WORKSPACE": "/elsewhere"}
    reply = _script(run, source, args=["--title", "周报"], env=env, redact=[SECRET])
    found = _output(reply)
    workspace = found["cwd"]
    skill = str(Path(workspace).parent / "pkg" / "skills" / SKILL)
    assert found["argv"] == [f"{skill}/scripts/run.py", "--title", "周报"]
    assert found["first"] == f"{skill}/scripts"
    assert found["env"]["PLATFORM"] == "demo"
    assert found["env"]["API_KEY"] == "[已脱敏]"
    assert found["own"] == {
        "AGENTPKG_SKILL_DIR": skill,
        "AGENTPKG_WORKSPACE": workspace,
        "AGENTPKG_IDEMPOTENCY_KEY": "req-1",
    }
    assert found["tmp"] is True
    assert (reply.frame.get("exit_code"), reply.snapshot) == (0, b"")


def test_script_exit_code_and_streams(run: Run) -> None:
    source = "import sys\nprint('out')\nprint('err', file=sys.stderr)\nsys.exit(7)\n"
    reply = _script(run, source)
    assert (reply.frame["status"], reply.frame.get("exit_code")) == ("succeeded", 7)
    assert reply.frame["stdout"]["text"] == "out\n"
    assert reply.frame["stderr"]["text"] == "err\n"


def test_uncaught_exception_is_exit_code_one(run: Run) -> None:
    reply = _script(run, "def go():\n    return 1 / 0\n\n\ngo()\n")
    assert (reply.frame["status"], reply.frame.get("exit_code")) == ("succeeded", 1)
    text = reply.frame["stderr"]["text"]
    assert f'File "skills/{SKILL}/scripts/run.py", line 5, in <module>' in text
    assert text.endswith("ZeroDivisionError: division by zero\n")
    assert text.count("File ") == 2


def test_interpreter_finishes_normally(run: Run) -> None:
    """和直接跑 python 一样：等非守护线程，跑 atexit，冲掉没换行的输出。"""
    source = """\
import atexit, sys, threading, time


def later():
    time.sleep(0.2)
    open("thread.txt", "w").write("done")


atexit.register(lambda: open("atexit.txt", "w").write("done"))
threading.Thread(target=later).start()
sys.stdout.write("no newline")
"""
    reply = _script(run, source)
    assert reply.frame["stdout"]["text"] == "no newline"
    assert set(read_snapshot(reply.snapshot)) == {"atexit.txt", "thread.txt"}


def test_exec_is_denied_and_can_be_caught(run: Run) -> None:
    source = """\
import json, os

try:
    os.execv("/bin/true", ["true"])
except OSError as exc:
    print(json.dumps({"errno": exc.errno}))
"""
    assert _output(_script(run, source)) == {"errno": errno.EPERM}


# ---------------------------------------------------------------- 和标准库同名的模块


def test_scripts_find_the_same_modules_as_a_direct_run(
    run: Run, run_directly: dict[str, str]
) -> None:
    """运行器在脚本之前就载入了几十个标准库模块，脚本不能因此导入不到自己的同名文件。"""
    package = skill_package({"run.py": WHO_IS_WHO, **NEIGHBOURS})
    reply = run(package, kind="script", entry="", script="scripts/run.py")
    assert reply.frame.get("exit_code") == 0, reply.frame
    assert _who(reply.frame["stdout"]["text"]) == {**run_directly, **STILL_WORKS}


def test_functions_find_the_same_modules_as_a_direct_run(
    run: Run, run_directly: dict[str, str]
) -> None:
    package = function_package({"tool.py": WHO_IS_WHO, **NEIGHBOURS})
    reply = run(package, kind="function", entry="tool:run")
    assert reply.frame["output"] == {**run_directly, **STILL_WORKS}, reply.frame["error"]


# ---------------------------------------------------------------- 任务放在哪


def _refuse(number: int) -> Callable[..., Any]:
    def fail(*_args: object, **_kwargs: object) -> Any:
        raise OSError(number, os.strerror(number))

    return fail


def test_the_job_does_not_need_room_in_the_workspace(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """工作区写满以后一个字节都写不进去：任务放在内存里，脚本照样起得来。"""
    monkeypatch.setattr(tempfile, "TemporaryFile", _refuse(errno.ENOSPC))
    reply = _script(run, "print('ran')\n")
    assert reply.frame["stdout"]["text"] == "ran\n"


def test_without_memfd_the_job_goes_to_a_deleted_file(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """内核或者沙箱的运行时没有 memfd 时退回临时文件，脚本看不到它。"""
    monkeypatch.setattr(os, "memfd_create", _refuse(errno.ENOSYS))
    reply = _script(run, "import os\nprint(os.listdir(os.environ['TMPDIR']))\n")
    assert reply.frame["stdout"]["text"] == "[]\n"


def test_no_room_for_the_job_at_all(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "memfd_create", _refuse(errno.ENOSYS))
    monkeypatch.setattr(tempfile, "TemporaryFile", _refuse(errno.ENOSPC))
    reply = _script(run, "print('ran')\n")
    assert _error_code(reply) == RESOURCE_LIMIT
    assert reply.frame["stdout"]["text"] == ""


# ---------------------------------------------------------------- 工作区


def test_second_run_sees_files_but_not_package_changes(run: Run) -> None:
    source = """\
import os
from pathlib import Path

skill = Path(os.environ["AGENTPKG_SKILL_DIR"])
notes = Path("notes.txt")
print(notes.read_text() if notes.exists() else "empty", (skill / "SKILL.md").stat().st_size)
notes.write_text("第一次写的")
(skill / "SKILL.md").write_text("changed")
(Path(os.environ["TMPDIR"]) / "scratch").write_text("x")
"""
    first = _script(run, source)
    assert first.frame.get("changes") == [
        {"path": "notes.txt", "size": len("第一次写的".encode()), "kind": "added"}
    ]
    assert first.frame.get("blocks") == {"workspace": len(first.snapshot)}
    assert set(read_snapshot(first.snapshot)) == {"notes.txt"}
    second = _script(run, source, first.snapshot)
    size = first.frame["stdout"]["text"].split()[-1]
    assert first.frame["stdout"]["text"] == f"empty {size}\n"
    assert second.frame["stdout"]["text"] == f"第一次写的 {size}\n"
    assert (second.frame.get("changes"), second.snapshot) == ([], b"")


def test_changes_of_every_kind(run: Run) -> None:
    before = build_snapshot({"keep.txt": "k", "edit.txt": "old", "gone/x.txt": "x"})
    source = """\
import os

open("edit.txt", "w").write("new")
os.remove("gone/x.txt")
os.rmdir("gone")
os.makedirs("out/sub")
open("out/sub/a.txt", "w").write("a")
os.symlink("/etc/hostname", "link")
"""
    reply = _script(run, source, before)
    assert reply.frame.get("changes") == [
        {"path": "edit.txt", "size": 3, "kind": "modified"},
        {"path": "gone/x.txt", "size": 0, "kind": "deleted"},
        {"path": "out/sub/a.txt", "size": 1, "kind": "added"},
    ]
    assert read_snapshot(reply.snapshot) == {
        "edit.txt": b"new",
        "keep.txt": b"k",
        "out/": b"",
        "out/sub/": b"",
        "out/sub/a.txt": b"a",
    }


def test_workspace_over_the_limit_keeps_the_output(run: Run) -> None:
    source = "print('ran')\nfor i in range(1001):\n    open(f'f{i}', 'w').close()\n"
    reply = _script(run, source)
    assert _error_code(reply) == WORKSPACE_TOO_LARGE
    assert reply.frame["stdout"]["text"] == "ran\n"
    assert reply.frame.get("exit_code") == 0


def test_snapshot_over_the_limit(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot, "SNAPSHOT_MAX_BYTES", 50_000)
    reply = _script(run, "import os\nopen('a.bin', 'wb').write(os.urandom(100_000))\n")
    assert _error_code(reply) == WORKSPACE_TOO_LARGE


@pytest.mark.parametrize(
    ("tail", "limits", "code"),
    [
        ("import time\ntime.sleep(60)\n", {"timeout_ms": 1000}, TIMEOUT),
        ("while True:\n    print('x' * 1000)\n", {"stream_total_bytes": 100_000}, OUTPUT_TOO_LARGE),
        ("import os, signal\nos.kill(os.getpid(), signal.SIGTERM)\n", {}, CODE_ERROR),
    ],
)
def test_unfinished_scripts_return_no_workspace(
    run: Run, tail: str, limits: dict[str, int], code: str
) -> None:
    """没跑完的脚本留下的可能是写了一半的文件：不返回，工作区保持执行前的样子。"""
    reply = _script(run, f"open('half.txt', 'w').write('half')\n{tail}", limits=limits)
    assert _error_code(reply) == code
    assert reply.frame.get("exit_code") is None


# ---------------------------------------------------------------- 从真的管道里读


def test_reads_blocks_from_a_pipe() -> None:
    """对方不关管道，块按长度读完就返回；多次小块写入也一样。"""
    package, workspace = noise(300_000), b"\n" + noise(70_000)
    wire = b"{}\n" + package + workspace
    read_fd, write_fd = os.pipe()

    def _write() -> None:
        for start in range(0, len(wire), 9973):
            os.write(write_fd, wire[start : start + 9973])

    writer = threading.Thread(target=_write)
    writer.start()
    try:
        reader = RequestReader(read_fd)
        assert reader.line(5) == b"{}"
        assert reader.block(len(package), 5) == package
        assert reader.block(len(workspace), 5) == workspace
        with pytest.raises(RequestError, match="只收到 0"):
            reader.block(1, 0.1)
    finally:
        writer.join()
        os.close(read_fd)
        os.close(write_fd)
