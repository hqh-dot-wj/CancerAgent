"""一次执行（5.1）和错误码（5.7）：用假驱动，在哪都能跑。"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest

from app.config import ExecutorSettings
from app.egress_client import UnavailableEgress
from app.execution import ExecutionService
from app.frame import FRAME_MAX_BYTES, MESSAGES
from app.generated.executor.v1 import executor_pb2
from app.sandbox.driver import DriverError
from app.sandbox.fake import Behavior, FakeDriver, FakeRun, failure_frame, success_frame
from app.sandbox.pool import PoolManager
from app.validation import validate_request
from tests.support import make_request, make_settings

SUCCEEDED = executor_pb2.EXECUTION_STATUS_SUCCEEDED
FAILED = executor_pb2.EXECUTION_STATUS_FAILED


@dataclass
class Harness:
    driver: FakeDriver
    pools: PoolManager
    service: ExecutionService
    settings: ExecutorSettings

    async def run(self, **overrides: Any) -> executor_pb2.ExecuteResponse:
        plan = validate_request(make_request(**overrides), self.settings)
        return await self.service.execute(plan)


async def _harness(behavior: Behavior | None = None, **overrides: Any) -> Harness:
    settings = make_settings(**{"warm_pool_size": 0, **overrides})
    driver = FakeDriver(behavior=behavior) if behavior else FakeDriver()
    pools = PoolManager(
        driver, settings=settings, image="sha256:img", egress_enabled=False, create_rate=1e6
    )
    service = ExecutionService(
        driver=driver, pools=pools, egress=UnavailableEgress(), settings=settings, kill_grace_s=0.05
    )
    return Harness(driver=driver, pools=pools, service=service, settings=settings)


@pytest.fixture
async def harness() -> AsyncIterator[Harness]:
    item = await _harness()
    yield item
    await item.pools.close()


def _limits(timeout_ms: int) -> executor_pb2.ExecutionLimits:
    return executor_pb2.ExecutionLimits(timeout_ms=timeout_ms, memory_mb=256)


async def _run_with(
    behavior: Behavior, **overrides: Any
) -> tuple[executor_pb2.ExecuteResponse, Harness]:
    item = await _harness(behavior)
    try:
        response = await item.run(**overrides)
    finally:
        await item.pools.close()
    return response, item


async def test_success_runs_once_and_removes_the_container(harness: Harness) -> None:
    response = await harness.run()
    assert response.status == SUCCEEDED
    assert response.output_json == b"{}"
    assert response.error_code == ""
    assert len(harness.driver.requests) == 1
    assert harness.driver.containers == {}
    assert harness.pools.live() == []


async def test_warm_container_is_used_and_pool_refilled() -> None:
    item = await _harness(warm_pool_size=1, memory_tiers_mb=(256,))
    item.pools.fill()
    await item.pools.settle()
    assert item.pools.idle_counts() == {"runc/256": 1}
    warm_id = item.pools.live()[0].id
    assert (await item.run()).status == SUCCEEDED
    assert warm_id not in item.driver.containers
    await item.pools.settle()
    assert item.pools.idle_counts() == {"runc/256": 1}
    assert item.pools.take_stats().hits == 1
    await item.pools.close()


async def test_secrets_reach_stdin_but_never_create_params(harness: Harness) -> None:
    response = await harness.run(
        source="def main():\n    return {'v': 'SOURCE-MARK'}\n",
        arguments_json=b'{"a": "ARG-MARK"}',
        secrets={"API_TOKEN": "TOKEN-MARK-123"},
    )
    assert response.status == SUCCEEDED
    created = json.dumps(harness.driver.created)
    for marker in ("TOKEN-MARK-123", "SOURCE-MARK", "ARG-MARK", "API_TOKEN"):
        assert marker not in created
    request = json.loads(harness.driver.requests[0])
    assert request["env"] == {"API_TOKEN": "TOKEN-MARK-123"}


async def test_runner_failure_keeps_its_code_and_message() -> None:
    response, _ = await _run_with(
        lambda _: FakeRun(stdout=failure_frame("CODE_ERROR", "boom", error_type="ValueError"))
    )
    assert response.status == FAILED
    assert response.error_code == "CODE_ERROR"
    assert response.error_message == "boom"


@pytest.mark.parametrize(
    "run",
    [
        FakeRun(stdout=b""),  # 没有结果帧
        FakeRun(stdout=b"garbage"),  # 不是 JSON
        FakeRun(stdout=success_frame({}), exit_code=1),  # 帧对、退出码不对
        FakeRun(stdout=b"x" * (FRAME_MAX_BYTES + 1)),  # 超过读的上限
    ],
)
async def test_bad_frame_or_exit_is_runner_error(run: FakeRun) -> None:
    response, item = await _run_with(lambda _: run)
    assert response.status == FAILED
    assert response.error_code == "RUNNER_ERROR"
    assert response.error_message == MESSAGES["RUNNER_ERROR"]
    assert item.driver.containers == {}


async def test_oversized_output_gets_the_container_killed() -> None:
    _, item = await _run_with(lambda _: FakeRun(stdout=b"x" * (FRAME_MAX_BYTES + 1), hang=True))
    assert item.driver.calls["kill"] >= 1


@pytest.mark.parametrize("stdout", [b"", success_frame({})])
async def test_oom_killed_is_memory_limit_even_with_a_frame(stdout: bytes) -> None:
    response, _ = await _run_with(lambda _: FakeRun(stdout=stdout, exit_code=137, oom_killed=True))
    assert response.error_code == "MEMORY_LIMIT"


async def test_hang_past_deadline_is_killed_and_reported_as_timeout() -> None:
    response, item = await _run_with(lambda _: FakeRun(hang=True), limits=_limits(50))
    assert response.status == FAILED
    assert response.error_code == "TIMEOUT"
    assert response.duration_ms >= 50
    assert item.driver.calls["kill"] >= 1
    assert item.driver.containers == {}


async def test_frame_without_exit_is_still_timeout() -> None:
    response, _ = await _run_with(
        lambda _: FakeRun(stdout=success_frame({}), hang=True), limits=_limits(50)
    )
    assert response.error_code == "TIMEOUT"


async def test_microvm_is_unavailable_without_touching_docker(harness: Harness) -> None:
    response = await harness.run(isolation=executor_pb2.ISOLATION_MICROVM)
    assert response.error_code == "ISOLATION_UNAVAILABLE"
    assert harness.driver.calls["create"] == 0


async def test_declared_domains_fail_before_any_container(harness: Harness) -> None:
    response = await harness.run(
        kind=executor_pb2.EXECUTION_KIND_FUNCTION, allowed_domains=["api.example.com"]
    )
    assert response.error_code == "SANDBOX_ERROR"
    assert harness.driver.created == []


@pytest.mark.parametrize("operation", ["create", "start", "attach", "write"])
async def test_docker_failures_before_the_code_runs_are_sandbox_error(
    harness: Harness, operation: str
) -> None:
    harness.driver.fail[operation] = DriverError(operation, "boom")
    response = await harness.run()
    assert response.error_code == "SANDBOX_ERROR"
    await harness.pools.settle()
    assert harness.driver.containers == {}
    del harness.driver.fail[operation]


async def test_inspect_failure_is_runner_error_and_container_still_removed(
    harness: Harness,
) -> None:
    harness.driver.fail["inspect"] = DriverError("inspect", "boom")
    response = await harness.run()
    assert response.error_code == "RUNNER_ERROR"
    assert harness.driver.containers == {}
    del harness.driver.fail["inspect"]


async def test_queue_timeout_is_sandbox_busy() -> None:
    item = await _harness(
        lambda _: FakeRun(stdout=success_frame({}), delay_s=0.3),
        max_concurrency=1,
        queue_wait_ms=50,
    )
    first = asyncio.create_task(item.run())
    await item.driver.until(lambda: len(item.driver.requests) == 1)
    second = await item.run()
    assert second.error_code == "SANDBOX_BUSY"
    assert (await first).status == SUCCEEDED
    assert item.service.take_counters().busy == 1
    await item.pools.close()


async def test_queued_execution_runs_when_a_slot_frees() -> None:
    item = await _harness(
        lambda _: FakeRun(stdout=success_frame({}), delay_s=0.05),
        max_concurrency=1,
        queue_wait_ms=2000,
    )
    results = await asyncio.gather(item.run(), item.run())
    assert [result.status for result in results] == [SUCCEEDED, SUCCEEDED]
    counters = item.service.take_counters()
    assert counters.executions == 2
    assert counters.queue_ms_max > 0
    await item.pools.close()


async def test_cancelled_execution_removes_its_container_in_background() -> None:
    item = await _harness(lambda _: FakeRun(hang=True))
    task = asyncio.create_task(item.run(limits=_limits(30_000)))
    await item.driver.until(lambda: len(item.driver.requests) == 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await item.pools.settle()
    assert item.driver.containers == {}
    await item.pools.close()


async def test_log_line_has_ids_and_timings_but_no_payload(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app")
    await harness.run(
        request_id="req-42\nforged",
        source="def main():\n    return {'v': 'SOURCE-MARK'}\n",
        arguments_json=b'{"a": "ARG-MARK"}',
        secrets={"API_TOKEN": "TOKEN-MARK-123"},
    )
    text = caplog.text
    assert "execution id=" in text
    assert "request_id=req-42?forged" in text
    assert "pool=runc/256" in text
    for marker in ("SOURCE-MARK", "ARG-MARK", "TOKEN-MARK-123", "API_TOKEN"):
        assert marker not in text
