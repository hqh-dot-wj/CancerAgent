"""真 Docker 上的驱动、预热池、执行流程和清理（runc 也行）。

默认不跑：-m sandbox 选上，运行镜像由 EXECUTOR_TEST_RUNTIME_IMAGE 给（tests/sandbox_image）。
"""

from __future__ import annotations

import asyncio
import json

import aiodocker
import pytest

from app.execution import ReadStatus, read_frame
from app.frame import FRAME_MAX_BYTES, parse_frame
from app.generated.executor.v1 import executor_pb2
from app.sandbox.driver import NotFound
from app.sandbox.spec import PoolKey, container_config
from app.validation import validate_request
from tests.sandbox_support import (
    OUR_CONTAINERS,
    SignallingDriver,
    cleanup_driver,
    docker_settings,
    execute,
    our_container_ids,
    running_service,
)
from tests.support import make_request

pytestmark = pytest.mark.sandbox

SUCCEEDED = executor_pb2.EXECUTION_STATUS_SUCCEEDED
WAIT_S = 60.0
ADD = "def main(a, b):\n    return {'sum': a + b}\n"
SPIN = "def main():\n    while True:\n        pass\n"
SLEEP = "import time\n\ndef main():\n    time.sleep(60)\n    return {}\n"
# 超出 256 MiB 的资源档：按 16 MiB 一块写满，最多 512 MiB
ALLOCATE = (
    "def main():\n"
    "    blocks = []\n"
    "    for _ in range(32):\n"
    "        blocks.append(b'x' * (16 * 1024 * 1024))\n"
    "    return {'blocks': len(blocks)}\n"
)
SECRET_VALUE = "x1-token-value"
SECRET_PROBE = (
    "import os\n\n"
    "def main():\n"
    f"    return {{'seen': os.environ.get('API_TOKEN') == '{SECRET_VALUE}'}}\n"
)


def _limits(timeout_ms: int) -> executor_pb2.ExecutionLimits:
    return executor_pb2.ExecutionLimits(timeout_ms=timeout_ms, memory_mb=256)


async def test_driver_round_trip(runtime_image: str) -> None:
    async with cleanup_driver() as driver:
        assert "runc" in (await driver.info()).runtimes
        image_id = await driver.image_id(runtime_image)
        assert image_id
        assert await driver.image_id("agentplatform-x1/missing:none") is None
        settings = docker_settings(runtime_image)
        key = PoolKey(image=image_id, runtime="runc", egress=False, tier_mb=256)
        config = container_config(
            key, workspace_mb=16, egress_socket="/nonexistent", labels=OUR_CONTAINERS
        )
        container_id = await driver.create(config)
        assert container_id in await our_container_ids(driver)
        await driver.start(container_id)
        plan = validate_request(
            make_request(source=ADD, arguments_json=b'{"a": 1, "b": 2}'), settings
        )
        async with driver.attach(container_id) as stream:
            await stream.write(plan.line)
            read = await read_frame(stream, timeout_s=WAIT_S, max_bytes=FRAME_MAX_BYTES)
        assert read.status is ReadStatus.COMPLETE
        frame = parse_frame(read.data, "code")
        assert frame is not None
        assert frame["output"] == {"sum": 3}
        assert await driver.wait(container_id, WAIT_S) == 0
        state = await driver.inspect(container_id)
        assert (state.running, state.exit_code, state.oom_killed) == (False, 0, False)
        await driver.remove(container_id)
        with pytest.raises(NotFound):
            await driver.inspect(container_id)
        await driver.remove(container_id)  # 已经删了：不报错
        await driver.kill(container_id)


async def test_executions_use_warm_containers_once_and_refill(runtime_image: str) -> None:
    async with cleanup_driver() as driver, running_service(runtime_image) as service:
        pools = service.pools
        assert pools is not None
        await pools.settle()
        assert pools.idle_counts() == {"runc/256": 1}
        warm_id = pools.live()[0].id
        response = await execute(service, source=ADD, arguments_json=b'{"a": 2, "b": 5}')
        assert response.status == SUCCEEDED
        assert json.loads(response.output_json) == {"sum": 7}
        failed = await execute(service, source="def main():\n    raise ValueError('boom')\n")
        assert (failed.error_code, failed.error_message) == ("CODE_ERROR", "boom")
        assert warm_id not in await our_container_ids(driver)
        await pools.settle()
        assert pools.idle_counts() == {"runc/256": 1}
    async with cleanup_driver() as driver:
        assert await our_container_ids(driver) == set()  # 关池时全删了


async def test_container_params_reach_docker_and_secrets_stay_out(runtime_image: str) -> None:
    async with (
        cleanup_driver(),
        running_service(runtime_image) as service,
        aiodocker.Docker() as docker,
    ):
        pools = service.pools
        assert pools is not None
        await pools.settle()
        assert pools.idle_counts() == {"runc/256": 1}
        data = await docker.containers.container(pools.live()[0].id).show()
        response = await execute(service, source=SECRET_PROBE, secrets={"API_TOKEN": SECRET_VALUE})
    assert json.loads(response.output_json) == {"seen": True}
    env = data["Config"]["Env"]
    assert not any("API_TOKEN" in item or SECRET_VALUE in item for item in env)
    assert data["Config"]["User"] == "65534:65534"
    assert data["Config"]["Labels"]["agentplatform.pool"] == "runc/256"
    host = data["HostConfig"]
    assert host["NetworkMode"] == "none"
    assert host["ReadonlyRootfs"] is True
    assert host["Memory"] == host["MemorySwap"] == 256 * 1024 * 1024
    assert host["PidsLimit"] == 64
    assert host["CapDrop"] == ["ALL"]
    assert host["SecurityOpt"] == ["no-new-privileges"]
    assert host["LogConfig"]["Type"] == "none"
    assert host["Tmpfs"]["/workspace"].startswith("rw,size=16m,noexec,nosuid,nodev")


async def test_hang_past_deadline_is_killed_as_timeout(runtime_image: str) -> None:
    async with (
        cleanup_driver() as driver,
        running_service(runtime_image, warm_pool_size=0) as service,
    ):
        response = await execute(service, source=SPIN, limits=_limits(500))
        assert response.error_code == "TIMEOUT"
        assert response.duration_ms >= 500
        assert await our_container_ids(driver) == set()


async def test_memory_over_the_tier_is_memory_limit(runtime_image: str) -> None:
    async with (
        cleanup_driver() as driver,
        running_service(runtime_image, warm_pool_size=0) as service,
    ):
        response = await execute(service, source=ALLOCATE, limits=_limits(30_000))
        assert response.error_code == "MEMORY_LIMIT"
        assert await our_container_ids(driver) == set()


async def test_cancelled_execution_removes_its_container(runtime_image: str) -> None:
    driver = SignallingDriver()
    async with (
        cleanup_driver() as observer,
        running_service(runtime_image, driver=driver, warm_pool_size=0) as service,
    ):
        pools = service.pools
        assert pools is not None
        task = asyncio.create_task(execute(service, source=SLEEP, limits=_limits(30_000)))
        async with asyncio.timeout(WAIT_S):
            await driver.written.wait()  # 用户代码开始跑了
        assert len(await our_container_ids(observer)) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with asyncio.timeout(WAIT_S):
            await pools.settle()  # 后台强删
        assert await our_container_ids(observer) == set()


async def test_startup_removes_leftover_containers(runtime_image: str) -> None:
    async with cleanup_driver() as driver:
        image_id = await driver.image_id(runtime_image)
        assert image_id
        key = PoolKey(image=image_id, runtime="runc", egress=False, tier_mb=256)
        config = container_config(
            key, workspace_mb=16, egress_socket="/nonexistent", labels=OUR_CONTAINERS
        )
        leftover = await driver.create(config)
        await driver.start(leftover)
        async with running_service(runtime_image, warm_pool_size=0):
            assert leftover not in await our_container_ids(driver)
