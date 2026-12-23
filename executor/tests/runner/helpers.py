"""运行器测试共用的请求构造和沙箱驱动。

沙箱测试用 aiodocker 走 Engine API，和 executor 一样；容器参数照 app/sandbox/spec.py（5.2），
另加标签 agentplatform.test=x2，每个容器在 finally 里按 id 删掉。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

import aiodocker
from aiodocker.containers import DockerContainer

from runner.protocol import (
    KIND_CODE,
    OUTPUT_MAX_BYTES,
    PROTOCOL_VERSION,
    STREAM_PREVIEW_BYTES,
    STREAM_TOTAL_MAX_BYTES,
    RunnerKind,
)

TEST_LABEL = "agentplatform.test"
TEST_LABEL_VALUE = "x2"
SANDBOX_USER = "65534:65534"
MIB = 1024 * 1024
DEFAULT_MEMORY_MB = 256
DEFAULT_WORKSPACE_MB = 72  # 和 EXECUTOR_WORKSPACE_MB 的默认值一致
PACKAGE_MB = 40
DEFAULT_TIMEOUT_MS = 10_000
RUN_TIMEOUT_SECONDS = 90  # 一次沙箱运行（创建、启动、执行、退出）最多等这么久
CPU_NANOS = 1_000_000_000
PIDS_LIMIT = 64


def make_limits(**overrides: int) -> dict[str, int]:
    limits = {
        "timeout_ms": DEFAULT_TIMEOUT_MS,
        "memory_mb": DEFAULT_MEMORY_MB,
        "output_bytes": OUTPUT_MAX_BYTES,
        "stream_bytes": STREAM_PREVIEW_BYTES,
        "stream_total_bytes": STREAM_TOTAL_MAX_BYTES,
    }
    return {**limits, **overrides}


def make_request(
    source: str,
    *,
    kind: RunnerKind = KIND_CODE,
    limits: dict[str, int] | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """一行请求的内容；fields 覆盖同名字段，limits 只覆盖给出的几项。"""
    request: dict[str, Any] = {
        "v": PROTOCOL_VERSION,
        "kind": kind,
        "source": source,
        "entry": "main",
        "arguments": {},
        "config": {},
        "idempotency_key": "req-1",
        "env": {},
        "limits": make_limits(**(limits or {})),
    }
    return {**request, **fields}


def request_line(request: dict[str, Any]) -> bytes:
    return (json.dumps(request) + "\n").encode()


@dataclass(frozen=True, slots=True)
class Sandbox:
    docker: aiodocker.Docker
    image: str
    runtime: str


@dataclass(frozen=True, slots=True)
class SandboxRun:
    frame: dict[str, Any] | None  # 退出码为 0 时 stdout 上的结果帧
    stdout: bytes
    stderr: bytes
    exit_code: int
    oom_killed: bool


def workspace_tmpfs(workspace_mb: int) -> str:
    return f"rw,size={workspace_mb}m,noexec,nosuid,nodev,uid=65534,gid=65534,mode=0700"


def container_config(
    sandbox: Sandbox,
    *,
    memory_mb: int = DEFAULT_MEMORY_MB,
    workspace_mb: int = DEFAULT_WORKSPACE_MB,
) -> dict[str, Any]:
    """和 app/sandbox/spec.py 的 container_config 一致的创建参数，加上测试标签。"""
    memory = memory_mb * MIB
    return {
        "Image": sandbox.image,
        "User": SANDBOX_USER,
        "Hostname": "sandbox",
        "Env": ["HOME=/workspace", "TMPDIR=/workspace/tmp", "PYTHONDONTWRITEBYTECODE=1"],
        "Labels": {TEST_LABEL: TEST_LABEL_VALUE},
        "OpenStdin": True,
        "StdinOnce": True,
        "AttachStdin": False,
        "AttachStdout": False,
        "AttachStderr": False,
        "Tty": False,
        "HostConfig": {
            "Runtime": sandbox.runtime,
            "NetworkMode": "none",
            "IpcMode": "private",
            "ReadonlyRootfs": True,
            "Tmpfs": {
                "/workspace": workspace_tmpfs(workspace_mb),
                "/pkg": workspace_tmpfs(PACKAGE_MB),
            },
            "Memory": memory,
            "MemorySwap": memory,
            "NanoCpus": CPU_NANOS,
            "PidsLimit": PIDS_LIMIT,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges"],
            "Privileged": False,
            "Init": False,
            "AutoRemove": False,
            "LogConfig": {"Type": "none", "Config": {}},
        },
    }


async def _talk(container: DockerContainer, line: bytes) -> tuple[bytes, bytes]:
    """attach 上 stdin、stdout、stderr，启动容器，写一行请求，读到容器退出。"""
    out, err = bytearray(), bytearray()
    async with container.attach(stdin=True, stdout=True, stderr=True) as stream:
        await container.start()
        if line:
            await stream.write_in(line)
        while (message := await stream.read_out()) is not None:
            (out if message.stream == 1 else err).extend(message.data)
    await container.wait()
    return bytes(out), bytes(err)


def _frame(stdout: bytes, exit_code: int) -> dict[str, Any] | None:
    if exit_code != 0 or not stdout.endswith(b"\n"):
        return None
    frame = json.loads(stdout)
    assert isinstance(frame, dict)
    return frame


async def run_in_sandbox(
    sandbox: Sandbox,
    line: bytes,
    *,
    memory_mb: int = DEFAULT_MEMORY_MB,
    workspace_mb: int = DEFAULT_WORKSPACE_MB,
) -> SandboxRun:
    """起一个容器跑一次请求；容器在 finally 里按 id 强删。"""
    config = container_config(sandbox, memory_mb=memory_mb, workspace_mb=workspace_mb)
    container = await sandbox.docker.containers.create(config)
    try:
        async with asyncio.timeout(RUN_TIMEOUT_SECONDS):
            stdout, stderr = await _talk(container, line)
        state = (await container.show())["State"]
    finally:
        await container.delete(force=True)
    exit_code = int(state["ExitCode"])
    return SandboxRun(
        frame=_frame(stdout, exit_code),
        stdout=stdout,
        stderr=stderr,
        exit_code=exit_code,
        oom_killed=bool(state.get("OOMKilled")),
    )


async def run_code(sandbox: Sandbox, source: str, **request: Any) -> dict[str, Any]:
    """跑一段代码，返回结果帧；没有帧时测试失败。request 是 make_request 的参数。"""
    run = await run_in_sandbox(sandbox, request_line(make_request(source, **request)))
    assert run.frame is not None, (run.exit_code, run.stderr)
    return run.frame
