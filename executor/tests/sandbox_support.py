"""sandbox 测试的公共件：真 Docker、x1 测试标签、测完按 ID 清理。

只碰带 agentplatform.managed=1 且 agentplatform.test=x1 的容器：别的代理和本机基础设施的容器不碰。
跑测试的那个容器打的是 agentplatform.test=x1-runner，不会被这里删掉。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from app.config import ExecutorSettings
from app.generated.executor.v1 import executor_pb2
from app.sandbox.docker import DockerDriver
from app.sandbox.driver import AttachedStream, managed_labels
from app.service import ExecutorService
from app.validation import validate_request
from tests.support import make_request

TEST_LABELS = {"agentplatform.test": "x1"}
OUR_CONTAINERS = managed_labels(TEST_LABELS)
KILL_GRACE_S = 0.5


def docker_settings(image: str, **overrides: Any) -> ExecutorSettings:
    values: dict[str, Any] = {
        "app_env": "dev",
        "sandbox_driver": "docker",
        "sandbox_runtime": "runc",
        "runtime_image": image,
        "require_mtls": False,
        "extra_labels": ("agentplatform.test=x1",),
        "warm_pool_size": 1,
        "memory_tiers_mb": (256,),
        "workspace_mb": 16,
        "max_concurrency": 4,
        "queue_wait_ms": 2000,
    }
    values.update(overrides)
    return ExecutorSettings(_env_file=None, **values)


class _Signalled:
    """写完请求就发信号的 attach 连接。"""

    def __init__(self, stream: AttachedStream, written: asyncio.Event) -> None:
        self._stream = stream
        self._written = written

    async def write(self, data: bytes) -> None:
        await self._stream.write(data)
        self._written.set()

    async def read(self) -> bytes | None:
        return await self._stream.read()


class SignallingDriver(DockerDriver):
    """请求写进沙箱时发信号：测试据此在用户代码运行期间动手，不靠固定时长的等待。"""

    def __init__(self) -> None:
        super().__init__()
        self.written = asyncio.Event()

    @asynccontextmanager
    async def attach(self, container_id: str) -> AsyncIterator[AttachedStream]:
        async with super().attach(container_id) as stream:
            yield _Signalled(stream, self.written)


async def our_container_ids(driver: DockerDriver) -> set[str]:
    return {item.id for item in await driver.list(OUR_CONTAINERS)}


@asynccontextmanager
async def cleanup_driver() -> AsyncIterator[DockerDriver]:
    """只用来查和清理的驱动：退出时按 ID 删掉带 x1 标签的沙箱容器。"""
    driver = DockerDriver()
    try:
        yield driver
    finally:
        for container_id in await our_container_ids(driver):
            await driver.remove(container_id)
        await driver.close()


@asynccontextmanager
async def running_service(
    image: str, *, driver: DockerDriver | None = None, **overrides: Any
) -> AsyncIterator[ExecutorService]:
    """起一个连真 Docker 的 ExecutorService；退出时关掉它（关池会删掉它的容器）。"""
    service = ExecutorService(
        docker_settings(image, **overrides),
        driver if driver is not None else DockerDriver(),
        kill_grace_s=KILL_GRACE_S,
    )
    try:
        await service.start()
        assert service.ready, service.problems
        yield service
    finally:
        await service.close()


async def execute(service: ExecutorService, **overrides: Any) -> executor_pb2.ExecuteResponse:
    executions = service.executions
    assert executions is not None
    plan = validate_request(make_request(**overrides), service.settings)
    return await executions.execute(plan)
