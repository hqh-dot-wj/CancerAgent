"""SandboxDriver 的 aiodocker 实现（docs/design/executor-v1.md 5.1）。

- 每次调用都显式给超时：外层一律套 asyncio.timeout；kill、delete、wait 另外传
  aiohttp.ClientTimeout，不传 float（float 会报弃用警告，int 会被静默忽略）；
  pull 是长操作，按它的签名传 float（换成 total 和 sock_read）。
- 读 stdout 不在这里限时：截止时间由执行流程按这次执行的超时算，在外面套。
- aiodocker 的 attach 不支持半关闭 stdin，所以协议不依赖 EOF（5.4）；断开 attach 时
  StdinOnce 的容器随之关掉 stdin。
"""

from __future__ import annotations

import asyncio
import json
import tarfile
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any

import aiodocker
import aiohttp
from aiodocker.containers import DockerContainer
from aiodocker.stream import Stream

from app.sandbox.driver import (
    AttachedStream,
    ContainerState,
    ContainerSummary,
    DriverError,
    EngineInfo,
    JsonObject,
    NotFound,
    RuntimeInfo,
)

CONNECT_TIMEOUT_S = 5.0
DEFAULT_TIMEOUT_S = 30.0
CREATE_TIMEOUT_S = 30.0
START_TIMEOUT_S = 30.0
ATTACH_TIMEOUT_S = 10.0
WRITE_TIMEOUT_S = 10.0
KILL_TIMEOUT_S = 10.0
REMOVE_TIMEOUT_S = 30.0
INSPECT_TIMEOUT_S = 10.0
LIST_TIMEOUT_S = 15.0
INFO_TIMEOUT_S = 10.0
PULL_TIMEOUT_S = 600.0
ARCHIVE_TIMEOUT_S = 15.0
IMAGE_FILE_MAX_BYTES = 1024 * 1024
# asyncio 侧比 HTTP 侧多等一点，让 aiohttp 先按自己的超时报错
OUTER_EXTRA_S = 2.0

STDOUT_STREAM = 1
HTTP_NOT_FOUND = 404
# kill 一个已经停了的容器、删一个正在删的容器，Docker 都回 409
GONE_STATUSES = frozenset({404, 409})


def _client_timeout(seconds: float) -> aiohttp.ClientTimeout:
    return aiohttp.ClientTimeout(total=seconds, connect=CONNECT_TIMEOUT_S)


@asynccontextmanager
async def _call(operation: str, timeout_s: float | None) -> AsyncIterator[None]:
    """限时，并把 aiodocker、aiohttp 的异常换成 DriverError。"""
    try:
        async with asyncio.timeout(timeout_s):
            yield
    except TimeoutError as exc:
        raise DriverError(operation, f"{timeout_s} 秒内没有完成") from exc
    except aiodocker.DockerError as exc:
        error_cls = NotFound if exc.status == HTTP_NOT_FOUND else DriverError
        raise error_cls(operation, str(exc.message), status=exc.status) from exc
    except (aiohttp.ClientError, OSError) as exc:
        raise DriverError(operation, type(exc).__name__) from exc


class _DockerStream:
    """attach 上的连接：写 stdin，读 stdout。"""

    def __init__(self, stream: Stream) -> None:
        self._stream = stream

    async def write(self, data: bytes) -> None:
        async with _call("write", WRITE_TIMEOUT_S):
            try:
                await self._stream.write_in(data)
            except AssertionError as exc:  # 连接断了以后，aiodocker 的断言先不成立
                raise DriverError("write", "连接已经断开") from exc

    async def read(self) -> bytes | None:
        async with _call("read", None):
            while True:
                message = await self._stream.read_out()
                if message is None:
                    return None
                if message.stream == STDOUT_STREAM:
                    return message.data


def _field(item: DockerContainer, name: str) -> Any:
    """GET /containers/json 的一个字段；DockerContainer 没有 get。"""
    try:
        return item[name]
    except KeyError:
        return None


def _summary(item: DockerContainer) -> ContainerSummary:
    return ContainerSummary(
        id=item.id,
        labels=dict(_field(item, "Labels") or {}),
        state=str(_field(item, "State") or ""),
        created_at=float(_field(item, "Created") or 0),
    )


def _runtimes(data: Mapping[str, Any]) -> dict[str, RuntimeInfo]:
    found: dict[str, RuntimeInfo] = {}
    for name, spec in (data.get("Runtimes") or {}).items():
        args = tuple(str(arg) for arg in spec.get("runtimeArgs") or ())
        found[str(name)] = RuntimeInfo(path=str(spec.get("path", "")), args=args)
    return found


def _single_file(archive: tarfile.TarFile) -> bytes:
    """GET /containers/{id}/archive 给的是 tar，里面就是要的那个文件。"""
    member = archive.next()
    if member is None or not member.isreg():
        raise DriverError("archive", "不是普通文件")
    if member.size > IMAGE_FILE_MAX_BYTES:
        raise DriverError("archive", f"超过 {IMAGE_FILE_MAX_BYTES} 字节")
    source = archive.extractfile(member)
    return source.read() if source is not None else b""


class DockerDriver:
    """经 Docker Engine API 管沙箱容器。要在事件循环里构造（aiohttp 的会话要求）。"""

    def __init__(self, url: str = "") -> None:
        timeout = aiohttp.ClientTimeout(total=DEFAULT_TIMEOUT_S, connect=CONNECT_TIMEOUT_S)
        self._docker = aiodocker.Docker(url=url or None, timeout=timeout)
        # attach 是长连接：只限建连，读写由调用方限时
        self._stream_timeout = aiohttp.ClientTimeout(
            connect=CONNECT_TIMEOUT_S, sock_connect=CONNECT_TIMEOUT_S
        )

    async def create(self, config: JsonObject) -> str:
        async with _call("create", CREATE_TIMEOUT_S):
            container = await self._docker.containers.create(config)
        return container.id

    async def start(self, container_id: str) -> None:
        container = self._docker.containers.container(container_id)
        async with _call("start", START_TIMEOUT_S):
            await container.start()

    @asynccontextmanager
    async def attach(self, container_id: str) -> AsyncIterator[AttachedStream]:
        container = self._docker.containers.container(container_id)
        stream = container.attach(stdin=True, stdout=True, timeout=self._stream_timeout)
        try:
            async with _call("attach", ATTACH_TIMEOUT_S):
                # 先建好连接（inspect 一次，再升级成原始流），不等第一次写才建；
                # Stream 的 __aexit__ 签名和 AbstractAsyncContextManager 对不上，所以直接调
                await stream.__aenter__()
            yield _DockerStream(stream)
        finally:
            await stream.close()

    async def wait(self, container_id: str, timeout_s: float) -> int:
        container = self._docker.containers.container(container_id)
        async with _call("wait", timeout_s + OUTER_EXTRA_S):
            result = await container.wait(timeout=_client_timeout(timeout_s))
        return int(result.get("StatusCode", -1))

    async def kill(self, container_id: str) -> None:
        container = self._docker.containers.container(container_id)
        try:
            async with _call("kill", KILL_TIMEOUT_S + OUTER_EXTRA_S):
                await container.kill(signal="SIGKILL", timeout=_client_timeout(KILL_TIMEOUT_S))
        except DriverError as exc:
            if exc.status not in GONE_STATUSES:
                raise

    async def remove(self, container_id: str) -> None:
        container = self._docker.containers.container(container_id)
        try:
            async with _call("remove", REMOVE_TIMEOUT_S + OUTER_EXTRA_S):
                await container.delete(
                    force=True, v=True, timeout=_client_timeout(REMOVE_TIMEOUT_S)
                )
        except DriverError as exc:
            if exc.status not in GONE_STATUSES:
                raise

    async def list(self, labels: Mapping[str, str]) -> Sequence[ContainerSummary]:
        filters = json.dumps({"label": [f"{key}={value}" for key, value in labels.items()]})
        async with _call("list", LIST_TIMEOUT_S):
            items = await self._docker.containers.list(all=True, filters=filters)
        return [_summary(item) for item in items]

    async def inspect(self, container_id: str) -> ContainerState:
        container = self._docker.containers.container(container_id)
        async with _call("inspect", INSPECT_TIMEOUT_S):
            data = await container.show()
        state = data.get("State") or {}
        return ContainerState(
            running=bool(state.get("Running")),
            exit_code=int(state.get("ExitCode", -1)),
            oom_killed=bool(state.get("OOMKilled")),
        )

    async def info(self) -> EngineInfo:
        async with _call("info", INFO_TIMEOUT_S):
            data = await self._docker.system.info()
        return EngineInfo(
            server_version=str(data.get("ServerVersion", "")), runtimes=_runtimes(data)
        )

    async def image_id(self, image: str) -> str | None:
        try:
            async with _call("image", INSPECT_TIMEOUT_S):
                data = await self._docker.images.inspect(image)
        except NotFound:
            return None
        return str(data.get("Id", "")) or None

    async def pull(self, image: str) -> None:
        async with _call("pull", PULL_TIMEOUT_S + OUTER_EXTRA_S):
            await self._docker.images.pull(image, timeout=PULL_TIMEOUT_S)

    async def read_image_file(self, image: str, path: str, labels: Mapping[str, str]) -> bytes:
        container_id = await self.create(
            {"Image": image, "Labels": dict(labels), "HostConfig": {"NetworkMode": "none"}}
        )
        try:
            container = self._docker.containers.container(container_id)
            async with _call("archive", ARCHIVE_TIMEOUT_S):
                archive = await container.get_archive(path)
            return _single_file(archive)
        finally:
            await self.remove(container_id)

    async def close(self) -> None:
        await self._docker.close()
