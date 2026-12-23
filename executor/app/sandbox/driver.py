"""沙箱驱动的窄接口（docs/design/executor-v1.md 5.1、5.6）。

executor 只经这个接口管容器：docker.py 是 aiodocker 实现，fake.py 给单元测试用。
- 驱动的错误一律是 DriverError，消息里只有操作名和 Docker 的报错，不含请求体、源码和密钥；
- 容器不存在时 inspect 抛 NotFound；kill、remove 对已经停了、已经删了的容器什么都不做；
- attach 只接 stdin 和 stdout：结果帧在 stdout 上，stderr 只有运行器自己的诊断，不读。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Protocol

# Engine API 的创建参数就是一个 JSON 对象
type JsonValue = str | int | float | bool | None | Mapping[str, JsonValue] | Sequence[JsonValue]
type JsonObject = Mapping[str, JsonValue]

MANAGED_LABEL = "agentplatform.managed"
POOL_LABEL = "agentplatform.pool"
MANAGED_VALUE = "1"


class DriverError(Exception):
    """一次 Docker 调用失败。"""

    def __init__(self, operation: str, detail: str, *, status: int = 0) -> None:
        super().__init__(f"{operation}: {detail}")
        self.operation = operation
        self.detail = detail
        self.status = status


class NotFound(DriverError):
    """容器或镜像不存在（Docker 返回 404）。"""


@dataclass(frozen=True, slots=True)
class ContainerSummary:
    """list 的一项。"""

    id: str
    labels: Mapping[str, str]
    state: str  # created、running、exited、dead……
    created_at: float  # Unix 时间，秒


@dataclass(frozen=True, slots=True)
class ContainerState:
    """inspect 取到的状态。"""

    running: bool
    exit_code: int
    oom_killed: bool


@dataclass(frozen=True, slots=True)
class RuntimeInfo:
    """docker info 里注册的一个运行时。"""

    path: str
    args: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EngineInfo:
    """docker info 里自检要用的部分。"""

    server_version: str
    runtimes: Mapping[str, RuntimeInfo] = field(default_factory=dict)


class AttachedStream(Protocol):
    """attach 上的 stdin 和 stdout。"""

    async def write(self, data: bytes) -> None:
        """写进容器的 stdin。"""
        ...

    async def read(self) -> bytes | None:
        """读 stdout 的下一段；容器的 stdout 关了（通常是容器退出）时返回 None。"""
        ...


class SandboxDriver(Protocol):
    """executor 用到的全部 Docker 操作。"""

    async def create(self, config: JsonObject) -> str:
        """按 Engine API 的创建参数建容器，返回容器 ID。"""
        ...

    async def start(self, container_id: str) -> None: ...

    def attach(self, container_id: str) -> AbstractAsyncContextManager[AttachedStream]:
        """接上 stdin 和 stdout；退出上下文时断开，StdinOnce 的容器随之关掉 stdin。"""
        ...

    async def wait(self, container_id: str, timeout_s: float) -> int:
        """等容器退出，返回退出码；超时抛 DriverError。"""
        ...

    async def kill(self, container_id: str) -> None:
        """发 SIGKILL；容器已经停了或不存在时什么都不做。"""
        ...

    async def remove(self, container_id: str) -> None:
        """强删容器；不存在时什么都不做。"""
        ...

    async def list(self, labels: Mapping[str, str]) -> Sequence[ContainerSummary]:
        """列出带全部这些标签的容器，包括已经停了的。"""
        ...

    async def inspect(self, container_id: str) -> ContainerState: ...

    async def info(self) -> EngineInfo: ...

    async def image_id(self, image: str) -> str | None:
        """本地镜像的 ID；本地没有时返回 None。"""
        ...

    async def pull(self, image: str) -> None:
        """按标签或摘要拉镜像。"""
        ...

    async def read_image_file(self, image: str, path: str, labels: Mapping[str, str]) -> bytes:
        """读镜像里的一个小文件：建一个带 labels 的容器，不启动，读完就删。

        没有这个文件时抛 NotFound，不是普通文件或者太大时抛 DriverError。
        """
        ...

    async def close(self) -> None: ...


def managed_labels(extra: Mapping[str, str]) -> dict[str, str]:
    """executor 管的容器都带的标签：清理和清扫按它找容器。"""
    return {MANAGED_LABEL: MANAGED_VALUE, **extra}
