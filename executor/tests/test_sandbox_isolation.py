"""沙箱的限额和隔离是否生效（13.1 里和运行器无关的几项），在真 Docker 上跑。

只用最小、无害的探测，看我们自己设的参数有没有生效：身份和权限、只读根目录、/workspace 的大小和
noexec、进程数上限、网络只有回环、两个执行互相看不到、读不到别的执行留下的文件。
连接只试文档保留地址 192.0.2.1，不连任何真实目标，不解析域名，不做逃逸尝试。
超时和内存档在 test_sandbox_docker.py。默认不跑：-m sandbox。
"""

from __future__ import annotations

import asyncio
import errno
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.generated.executor.v1 import executor_pb2
from app.service import ExecutorService
from tests.sandbox_support import SignallingDriver, cleanup_driver, execute, running_service

pytestmark = pytest.mark.sandbox

WORKSPACE_MB = 16
WAIT_S = 60.0

IDENTITY = """
import os
import stat

def main():
    info = os.stat("/workspace")
    with open("/proc/self/status") as handle:
        status = dict(line.split(":", 1) for line in handle if ":" in line)
    return {
        "uid": os.getuid(),
        "gid": os.getgid(),
        "workspace_owner": info.st_uid,
        "workspace_mode": stat.S_IMODE(info.st_mode),
        "cap_eff": status["CapEff"].strip(),
        "no_new_privs": status["NoNewPrivs"].strip(),
        "hostname": os.uname().nodename,
    }
"""

READ_ONLY_ROOT = """
def main():
    results = {}
    for path in ("/probe.txt", "/opt/probe.txt", "/tmp/probe.txt"):
        try:
            open(path, "w").close()
            results[path] = 0
        except OSError as exc:
            results[path] = exc.errno
    return results
"""

FILL_WORKSPACE = """
def main(limit_mb):
    chunk = b"x" * (1024 * 1024)
    written = 0
    try:
        for index in range(limit_mb + 8):
            with open(f"/workspace/fill{index}", "wb") as handle:
                handle.write(chunk)
            written += 1
    except OSError as exc:
        return {"written_mb": written, "errno": exc.errno}
    return {"written_mb": written, "errno": 0}
"""

# 挂载参数直接读；再试一次执行：noexec 下是 EACCES，运行器拒绝 execve 时是 EPERM
NOEXEC = """
import os

def main():
    flags = os.statvfs("/workspace").f_flag
    path = "/workspace/probe"
    with open(path, "w") as handle:
        handle.write("#!/bin/sh\\nexit 0\\n")
    os.chmod(path, 0o755)
    try:
        os.execv(path, [path])
    except OSError as exc:
        exec_errno = exc.errno
    return {
        "noexec": bool(flags & os.ST_NOEXEC),
        "nosuid": bool(flags & os.ST_NOSUID),
        "nodev": bool(flags & os.ST_NODEV),
        "root_read_only": bool(os.statvfs("/").f_flag & os.ST_RDONLY),
        "exec_errno": exec_errno,
    }
"""

# 最多 fork attempts 个只睡觉的子进程，到上限时 fork 失败；收尾时全部杀掉回收
PROCESS_LIMIT = """
import os
import signal
import time

def main(attempts):
    children = []
    blocked = False
    try:
        for _ in range(attempts):
            pid = os.fork()
            if pid == 0:
                time.sleep(30)
                os._exit(0)
            children.append(pid)
    except OSError:
        blocked = True
    finally:
        for pid in children:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
    return {"spawned": len(children), "blocked": blocked}
"""

# 只看网卡，再试连文档保留地址（RFC 5737，不会路由到任何真实主机）
NETWORK = """
import socket

def main():
    interfaces = sorted(name for _, name in socket.if_nameindex())
    try:
        socket.create_connection(("192.0.2.1", 443), timeout=1).close()
        connected = True
    except OSError:
        connected = False
    return {"interfaces": interfaces, "connected": connected}
"""

# 执行 A：fork 几个只睡觉的子进程，撑一会儿再收掉
HOLD_PROCESSES = """
import os
import signal
import time

def main(count, seconds):
    children = []
    for _ in range(count):
        pid = os.fork()
        if pid == 0:
            time.sleep(seconds + 5)
            os._exit(0)
        children.append(pid)
    time.sleep(seconds)
    for pid in children:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
    return {"held": len(children)}
"""

LIST_PROCESSES = """
import os

def main():
    return {"pids": sorted(int(name) for name in os.listdir("/proc") if name.isdigit())}
"""

WRITE_MARKER = """
def main(marker):
    with open("/workspace/marker.txt", "w") as handle:
        handle.write(marker)
    return {"written": True}
"""

LOOK_FOR_MARKER = """
import os

def main():
    return {"exists": os.path.exists("/workspace/marker.txt")}
"""


def _limits(timeout_ms: int) -> executor_pb2.ExecutionLimits:
    return executor_pb2.ExecutionLimits(timeout_ms=timeout_ms, memory_mb=256)


async def _output(service: ExecutorService, source: str, **arguments: Any) -> dict[str, Any]:
    response = await execute(service, source=source, arguments_json=json.dumps(arguments).encode())
    assert response.status == executor_pb2.EXECUTION_STATUS_SUCCEEDED, response.error_message
    output: dict[str, Any] = json.loads(response.output_json)
    return output


@pytest.fixture
async def driver() -> SignallingDriver:
    """要在事件循环里构造（aiohttp 的会话要求）。"""
    return SignallingDriver()


@pytest.fixture
async def service(runtime_image: str, driver: SignallingDriver) -> AsyncIterator[ExecutorService]:
    async with (
        cleanup_driver(),
        running_service(runtime_image, driver=driver, workspace_mb=WORKSPACE_MB) as item,
    ):
        yield item


async def test_runs_as_nobody_without_capabilities(service: ExecutorService) -> None:
    output = await _output(service, IDENTITY)
    assert (output["uid"], output["gid"]) == (65534, 65534)
    assert output["workspace_owner"] == 65534
    assert output["workspace_mode"] == 0o700
    assert output["cap_eff"] == "0000000000000000"
    assert output["no_new_privs"] == "1"
    assert output["hostname"] == "sandbox"


async def test_root_filesystem_is_read_only(service: ExecutorService) -> None:
    output = await _output(service, READ_ONLY_ROOT)
    assert set(output.values()) == {errno.EROFS}


async def test_workspace_is_size_limited(service: ExecutorService) -> None:
    output = await _output(service, FILL_WORKSPACE, limit_mb=WORKSPACE_MB)
    assert output["errno"] == errno.ENOSPC
    assert output["written_mb"] <= WORKSPACE_MB


async def test_workspace_is_noexec(service: ExecutorService) -> None:
    output = await _output(service, NOEXEC)
    assert (output["noexec"], output["nosuid"], output["nodev"]) == (True, True, True)
    assert output["root_read_only"] is True
    assert output["exec_errno"] in (errno.EACCES, errno.EPERM)


async def test_process_count_is_capped(service: ExecutorService) -> None:
    output = await _output(service, PROCESS_LIMIT, attempts=100)
    assert output["blocked"] is True
    assert output["spawned"] < 64


async def test_network_has_only_loopback(service: ExecutorService) -> None:
    assert await _output(service, NETWORK) == {"interfaces": ["lo"], "connected": False}


async def test_concurrent_executions_cannot_see_each_others_processes(
    service: ExecutorService, driver: SignallingDriver
) -> None:
    driver.written.clear()
    arguments = json.dumps({"count": 5, "seconds": 3}).encode()
    holder = asyncio.create_task(
        execute(service, source=HOLD_PROCESSES, arguments_json=arguments, limits=_limits(20_000))
    )
    async with asyncio.timeout(WAIT_S):
        await driver.written.wait()  # A 已经在跑
    listing = await _output(service, LIST_PROCESSES)
    held = await holder
    assert json.loads(held.output_json) == {"held": 5}
    assert len(listing["pids"]) < 5  # 只看得到自己这次执行的进程


async def test_next_execution_cannot_read_files_left_by_the_previous_one(
    service: ExecutorService,
) -> None:
    assert await _output(service, WRITE_MARKER, marker="x1-marker") == {"written": True}
    assert await _output(service, LOOK_FOR_MARKER) == {"exists": False}
