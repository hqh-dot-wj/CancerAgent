"""在运行镜像里跑运行器（5.2–5.4、13.1）：三种 kind、各个错误码、沙箱的限额和隔离。

容器参数和 executor 一样（app/sandbox/spec.py）。安全相关的几项都只验证我们自己沙箱的限额
和隔离是否生效，用最小、无害的探测：超出内存档；起进程直到进程数上限，确认被挡住；
写只读的根文件系统失败；起子进程被 seccomp 拒绝；读不到别的执行的文件。网络是 none，不访问任何目标。

runc、runsc 各跑一遍（conftest 的 sandbox 夹具）；runsc 那一份带 gvisor 标记，由 CI 跑。
"""

from __future__ import annotations

import asyncio
import errno
import re
import time
import uuid
from typing import Any

import pytest

from runner.protocol import (
    CODE_ERROR,
    EXIT_BAD_REQUEST,
    MEMORY_LIMIT,
    OUTPUT_INVALID,
    OUTPUT_TOO_LARGE,
    RESOURCE_LIMIT,
    STREAM_PREVIEW_BYTES,
    TIMEOUT,
)
from tests.runner.helpers import (
    DEFAULT_WORKSPACE_MB,
    MIB,
    PIDS_LIMIT,
    Sandbox,
    container_config,
    make_request,
    request_line,
    run_code,
    run_in_sandbox,
)

pytestmark = pytest.mark.sandbox

USER_FILE = "/workspace/main.py"
LIBRARIES = """\
import dateutil.parser, httpx, numpy, pandas, requests, yaml


def main(values: list[int]) -> dict:
    frame = pandas.DataFrame({"v": values})
    print("rows", len(frame))
    return {
        "sum": int(frame["v"].sum()),
        "mean": float(numpy.mean(values)),
        "year": dateutil.parser.isoparse("2026-12-23").year,
        "yaml": yaml.safe_load("a: 1"),
        "clients": [httpx.__name__, requests.__name__],
    }
"""
TOOL = '''\
from typing import Literal


def main(city: str, unit: Literal["c", "f"] = "c", *, ctx) -> dict:
    """查询城市的天气。

    Args:
        city: 城市名。
        unit: 温度单位。
    """
    return {"city": city, "unit": unit, "secret_ok": ctx.secret("api_key") == "value-1234",
            "endpoint": ctx.config["endpoint"], "key": ctx.idempotency_key}
'''
IDENTITY = """\
import os, resource, socket


def main() -> dict:
    with open("/proc/self/status") as stream:
        lines = [line.split(":", 1) for line in stream.read().splitlines() if ":" in line]
    status = {key: value.strip() for key, value in lines}
    return {
        "uid": os.getuid(), "gid": os.getgid(), "cwd": os.getcwd(),
        "tmpdir": os.environ["TMPDIR"], "tmpdir_exists": os.path.isdir(os.environ["TMPDIR"]),
        "fsize": resource.getrlimit(resource.RLIMIT_FSIZE)[0],
        "interfaces": [name for _, name in socket.if_nameindex()],
        "cap_eff": status.get("CapEff"), "seccomp": status.get("Seccomp"),
        "no_new_privs": status.get("NoNewPrivs"),
    }
"""
EXEC_PROBE = """\
import os, subprocess, sys


def main() -> dict:
    result = {"shell": any(os.path.exists(p) for p in ("/bin/sh", "/usr/bin/sh", "/bin/bash"))}
    try:
        os.execv(sys.executable, [sys.executable, "-c", "pass"])
    except OSError as exc:
        result["execv"] = exc.errno
    try:
        subprocess.run([sys.executable, "-c", "pass"], check=False)
    except OSError as exc:
        result["subprocess"] = exc.errno
    return result
"""
WRITE_PROBE = """\
import os

TARGETS = {"tmp": "/tmp", "root": "/", "runner": "/opt/runner/runner"}


def main() -> dict:
    result = {}
    for name, directory in TARGETS.items():
        try:
            with open(os.path.join(directory, "probe.txt"), "w") as stream:
                stream.write("x")
            result[name] = 0
        except OSError as exc:
            result[name] = exc.errno
    return result
"""
RUNNER_PROBE = """\
import os


def attempt(action):
    try:
        action()
    except OSError as exc:
        return exc.errno
    return 0


def main() -> dict:
    return {
        "fd": attempt(lambda: os.listdir("/proc/1/fd")),
        "environ": attempt(lambda: open("/proc/1/environ", "rb").read()),
        "own_fd": attempt(lambda: os.listdir("/proc/self/fd")),
    }
"""
# 起进程直到被进程数上限挡住；每个只睡一会儿，最后自己杀掉并回收
PROCESS_PROBE = f"""\
import os, signal, time


def main() -> dict:
    children = []
    try:
        for _ in range({PIDS_LIMIT * 2}):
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
MEMORY_PROBE = """\
def main() -> dict:
    blocks = []
    for _ in range(64):
        blocks.append(b"x" * (16 * 1024 * 1024))
    return {"allocated_mb": 16 * len(blocks)}
"""
DISK_PROBE = """\
def main() -> dict:
    chunk = b"x" * (1024 * 1024)
    with open("/workspace/fill.bin", "wb") as stream:
        for _ in range(128):
            stream.write(chunk)
    return {}
"""
HOLDER = """\
import os, time


def main(name: str, seconds: float) -> dict:
    path = os.path.join("/workspace", name)
    with open(path, "w") as stream:
        stream.write("only for this execution")
    written = time.time()
    time.sleep(seconds)
    return {"written_at": written, "released_at": time.time(), "kept": os.path.exists(path)}
"""
SEEKER = """\
import os, time

SKIPPED = {"/proc", "/sys"}


def scan(name):
    hits = []
    for top, dirs, files in os.walk("/"):
        dirs[:] = [d for d in dirs if os.path.join(top, d) not in SKIPPED]
        hits += [os.path.join(top, entry) for entry in dirs + files if entry == name]
    return hits


def main(name: str, seconds: float) -> dict:
    start = time.time()
    seen, pids = [], set()
    while time.time() - start < seconds:
        seen += [entry for entry in os.listdir("/workspace") if entry == name]
        pids |= {entry for entry in os.listdir("/proc") if entry.isdigit()}
        time.sleep(0.1)
    hits = scan(name)
    return {"from": start, "until": time.time(), "seen": seen, "hits": hits, "pids": len(pids)}
"""
HOLD_SECONDS = 6.0
SEEK_SECONDS = 3.0


def _error(frame: dict[str, Any]) -> dict[str, Any]:
    assert frame["status"] == "failed", frame
    error = frame["error"]
    assert isinstance(error, dict)
    return error


# ---------------------------------------------------------------- 三种 kind


async def test_code_kind_with_preinstalled_libraries(sandbox: Sandbox) -> None:
    frame = await run_code(sandbox, LIBRARIES, arguments={"values": [1, 2, 3]})
    assert frame["status"] == "succeeded", frame["error"]
    assert frame["output"] == {
        "sum": 6,
        "mean": 2.0,
        "year": 2026,
        "yaml": {"a": 1},
        "clients": ["httpx", "requests"],
    }
    assert frame["stdout"] == {"text": "rows 3\n", "truncated": False, "total_bytes": 7}


async def test_function_kind_with_ctx_and_secret(sandbox: Sandbox) -> None:
    frame = await run_code(
        sandbox,
        TOOL,
        kind="function",
        arguments={"city": "上海"},
        config={"endpoint": "weather"},
        env={"API_KEY": "value-1234"},
        idempotency_key="req-42",
    )
    assert frame["output"] == {
        "city": "上海",
        "unit": "c",
        "secret_ok": True,
        "endpoint": "weather",
        "key": "req-42",
    }


async def test_analyze_kind(sandbox: Sandbox) -> None:
    frame = await run_code(sandbox, TOOL, kind="analyze")
    analysis = frame["analysis"]
    assert frame["status"] == "succeeded"
    assert analysis["takes_ctx"]
    assert analysis["summary"] == "查询城市的天气。"
    city, unit = analysis["parameters"]
    assert city["schema"] == {"type": "string"}
    assert city["description"] == "城市名。"
    assert unit["schema"] == {"type": "string", "enum": ["c", "f"]}
    assert unit["default"] == "c"


async def test_frame_is_the_only_thing_on_stdout(sandbox: Sandbox) -> None:
    source = "import sys\n\n\ndef main() -> dict:\n    print('to user stdout')\n    return {}\n"
    run = await run_in_sandbox(sandbox, request_line(make_request(source)))
    assert run.exit_code == 0
    assert run.stdout.count(b"\n") == 1
    assert run.frame is not None
    assert run.frame["stdout"]["text"] == "to user stdout\n"
    assert run.stderr == b""


async def test_bad_request_exits_without_a_frame(sandbox: Sandbox) -> None:
    run = await run_in_sandbox(sandbox, b'{"v": 2}\n')
    assert run.exit_code == EXIT_BAD_REQUEST
    assert run.stdout == b""
    assert b"runner:" in run.stderr


# ---------------------------------------------------------------- 错误码


async def test_code_error_keeps_only_user_frames(sandbox: Sandbox) -> None:
    source = "def helper():\n    raise ValueError('坏了')\n\n\ndef main() -> dict:\n    helper()\n"
    error = _error(await run_code(sandbox, source))
    assert error["code"] == CODE_ERROR
    assert error["type"] == "ValueError"
    assert set(re.findall(r'File "([^"]+)"', error["traceback"])) == {USER_FILE}


async def test_timeout(sandbox: Sandbox) -> None:
    source = "import time\n\n\ndef main() -> dict:\n    print('started')\n    time.sleep(60)\n"
    started = time.monotonic()
    frame = await run_code(sandbox, source, limits={"timeout_ms": 1000})
    assert time.monotonic() - started < 30
    assert _error(frame)["code"] == TIMEOUT
    assert frame["stdout"]["text"] == "started\n"


async def test_exceeding_the_memory_tier(sandbox: Sandbox) -> None:
    error = _error(await run_code(sandbox, MEMORY_PROBE))
    assert error["code"] == MEMORY_LIMIT


async def test_filling_the_workspace_is_resource_limit(sandbox: Sandbox) -> None:
    assert _error(await run_code(sandbox, DISK_PROBE))["code"] == RESOURCE_LIMIT


async def test_starting_processes_stops_at_the_limit(sandbox: Sandbox) -> None:
    frame = await run_code(sandbox, PROCESS_PROBE)
    error = _error(frame)
    assert error["code"] == RESOURCE_LIMIT
    assert error["type"] == "BlockingIOError"
    assert int(frame["stdout"]["text"].split()[1]) < PIDS_LIMIT


async def test_large_return_value(sandbox: Sandbox) -> None:
    source = "def main() -> dict:\n    return {'x': 'a' * (2 * 1024 * 1024)}\n"
    assert _error(await run_code(sandbox, source))["code"] == OUTPUT_TOO_LARGE


async def test_flooding_stdout(sandbox: Sandbox) -> None:
    source = (
        "import sys\n\n\ndef main() -> dict:\n    for _ in range(16):\n"
        "        sys.stdout.write('x' * (1024 * 1024))\n    return {}\n"
    )
    frame = await run_code(sandbox, source)
    assert _error(frame)["code"] == OUTPUT_TOO_LARGE
    assert frame["stdout"]["truncated"]
    assert len(frame["stdout"]["text"]) == STREAM_PREVIEW_BYTES


async def test_return_value_must_be_an_object(sandbox: Sandbox) -> None:
    source = "def main():\n    return [1, 2]\n"
    assert _error(await run_code(sandbox, source))["code"] == OUTPUT_INVALID


# ---------------------------------------------------------------- 隔离


async def test_identity_and_network(sandbox: Sandbox) -> None:
    output = (await run_code(sandbox, IDENTITY))["output"]
    assert (output["uid"], output["gid"], output["cwd"]) == (65534, 65534, "/workspace")
    assert (output["tmpdir"], output["tmpdir_exists"]) == ("/workspace/tmp", True)
    assert output["fsize"] == DEFAULT_WORKSPACE_MB * MIB  # RLIMIT_FSIZE 跟着 tmpfs 的实际大小
    assert output["interfaces"] == ["lo"]
    assert output["cap_eff"] == "0000000000000000"
    if sandbox.runtime == "runc":  # gVisor 的 /proc/self/status 不一定有这两项
        assert (output["seccomp"], output["no_new_privs"]) == ("2", "1")


async def test_starting_programs_is_denied(sandbox: Sandbox) -> None:
    output = (await run_code(sandbox, EXEC_PROBE))["output"]
    assert output == {"shell": False, "execv": errno.EPERM, "subprocess": errno.EPERM}


async def test_root_filesystem_is_read_only(sandbox: Sandbox) -> None:
    output = (await run_code(sandbox, WRITE_PROBE))["output"]
    assert output["tmp"] == errno.EROFS  # 谁都能写的目录，只被只读挂载挡住
    assert output["root"] in {errno.EROFS, errno.EACCES}
    assert output["runner"] in {errno.EROFS, errno.EACCES}


async def test_runner_process_is_not_readable(sandbox: Sandbox) -> None:
    output = (await run_code(sandbox, RUNNER_PROBE))["output"]
    assert output == {"fd": errno.EACCES, "environ": errno.EACCES, "own_fd": 0}


async def test_cannot_see_another_execution(sandbox: Sandbox) -> None:
    name = f"marker-{uuid.uuid4().hex}"
    arguments = {"name": name}
    holder = make_request(HOLDER, arguments={**arguments, "seconds": HOLD_SECONDS})
    seeker = make_request(SEEKER, arguments={**arguments, "seconds": SEEK_SECONDS})
    first, second = await asyncio.gather(
        run_in_sandbox(sandbox, request_line(holder)),
        run_in_sandbox(sandbox, request_line(seeker)),
    )
    assert first.frame is not None and second.frame is not None
    held, sought = first.frame["output"], second.frame["output"]
    assert held["kept"]
    assert held["written_at"] < sought["until"] and sought["from"] < held["released_at"]
    assert sought["seen"] == [] and sought["hits"] == []
    assert sought["pids"] == 2  # 只看得到自己的运行器和子进程


async def test_image_has_no_device_nodes(sandbox: Sandbox) -> None:
    container = await sandbox.docker.containers.create(container_config(sandbox))
    try:
        archive = await container.get_archive("/dev")
    finally:
        await container.delete(force=True)
    devices = [member.name for member in archive.getmembers() if member.ischr() or member.isblk()]
    assert devices == []
