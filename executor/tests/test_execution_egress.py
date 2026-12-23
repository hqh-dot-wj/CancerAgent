"""出网的执行（5.1、6.1、6.3）和响应的脱敏（第 7 节）：用假驱动和记录调用的假出网客户端。"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from app.config import ExecutorSettings
from app.egress_client import EgressError, EgressGrant
from app.egress_proxy.registry import GRANT_TTL_MAX_SECONDS
from app.execution import ExecutionService
from app.generated.executor.v1 import executor_pb2
from app.redact import MARKER
from app.sandbox.driver import POOL_LABEL, DriverError
from app.sandbox.fake import Behavior, FakeDriver, FakeRun, failure_frame, success_frame
from app.sandbox.pool import PoolManager
from app.validation import validate_request
from tests.redaction_support import SECRET
from tests.support import make_request, make_settings

SUCCEEDED = executor_pb2.EXECUTION_STATUS_SUCCEEDED
DOMAIN = "api.example.test"
WAIT_S = 5.0


@dataclass
class RecordingEgress:
    """记下登记和撤销；revoke 时顺带记一下当时还有几个容器。"""

    up: bool = True
    register_error: EgressError | None = None
    revoke_error: EgressError | None = None
    grants: list[EgressGrant] = field(default_factory=list)
    revoked: list[str] = field(default_factory=list)
    containers_at_revoke: list[int] = field(default_factory=list)
    count_containers: Callable[[], int] = lambda: 0
    revoked_event: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def available(self) -> bool:
        return self.up

    @property
    def generation(self) -> int:
        return 0

    async def ping(self) -> bool:
        return self.up

    async def register(self, grant: EgressGrant) -> None:
        self.grants.append(grant)
        if self.register_error is not None:
            raise self.register_error

    async def revoke(self, execution_id: str) -> None:
        self.revoked.append(execution_id)
        self.containers_at_revoke.append(self.count_containers())
        self.revoked_event.set()
        if self.revoke_error is not None:
            raise self.revoke_error


@dataclass
class Harness:
    driver: FakeDriver
    pools: PoolManager
    service: ExecutionService
    egress: RecordingEgress

    async def run(self, **overrides: Any) -> executor_pb2.ExecuteResponse:
        fields: dict[str, Any] = {
            "kind": executor_pb2.EXECUTION_KIND_FUNCTION,
            "allowed_domains": [DOMAIN],
            "secrets": {"API_KEY": SECRET},
        }
        fields.update(overrides)
        settings = make_settings(warm_pool_size=0)
        plan = validate_request(make_request(**fields), settings)
        return await self.service.execute(plan)

    @property
    def token(self) -> str:
        assert len(self.egress.grants) == 1
        return self.egress.grants[0].token


def _harness(behavior: Behavior | None = None, egress: RecordingEgress | None = None) -> Harness:
    settings = make_settings(warm_pool_size=0)
    driver = FakeDriver(behavior=behavior) if behavior else FakeDriver()
    egress = egress if egress is not None else RecordingEgress()
    egress.count_containers = lambda: len(driver.containers)
    pools = PoolManager(
        driver, settings=settings, image="sha256:img", egress_enabled=True, create_rate=1e6
    )
    service = ExecutionService(
        driver=driver, pools=pools, egress=egress, settings=settings, kill_grace_s=0.05
    )
    return Harness(driver=driver, pools=pools, service=service, egress=egress)


@pytest.fixture
async def harness() -> AsyncIterator[Harness]:
    item = _harness()
    yield item
    await item.pools.close()


def _token_of(request: dict[str, object]) -> str:
    env = request["env"]
    assert isinstance(env, dict)
    return str(env["HTTPS_PROXY"]).split(":")[2].split("@")[0]


def _echo_everything(request: dict[str, object]) -> FakeRun:
    """把令牌和密钥写进返回值、stdout 和 stderr，看 executor 返回前有没有脱敏。"""
    token = _token_of(request)
    frame = json.loads(success_frame({token: SECRET, "nested": [f"t={token}"]}, stdout=token))
    frame["stderr"]["text"] = f"key={SECRET}"
    return FakeRun(stdout=json.dumps(frame).encode())


async def test_token_reaches_stdin_but_never_create_params(harness: Harness) -> None:
    started = time.time()
    response = await harness.run()
    assert response.status == SUCCEEDED
    grant = harness.egress.grants[0]
    assert grant.domains == (DOMAIN,)
    assert grant.expires_at > started
    request = json.loads(harness.driver.requests[0])
    url = f"http://exec:{grant.token}@127.0.0.1:3128"
    assert request["egress"] is True
    assert request["env"]["HTTPS_PROXY"] == url
    assert request["env"]["http_proxy"] == url
    assert request["env"]["NO_PROXY"] == ""
    assert request["env"]["API_KEY"] == SECRET
    assert sorted(request["redact"]) == sorted([SECRET, grant.token])
    created = json.dumps(harness.driver.created)
    assert grant.token not in created
    assert SECRET not in created
    assert grant.token_sha256 not in created


def _upper_bound(name: str) -> int:
    """配置项允许的最大值（Field 的 le）。"""
    return next(
        item.le for item in ExecutorSettings.model_fields[name].metadata if hasattr(item, "le")
    )


async def test_grant_for_the_longest_execution_fits_the_proxy_ttl() -> None:
    """配置允许的最长执行（按真的 KILL_GRACE），授权有效期也在代理收的范围里，不会登记时被拒。"""
    longest_ms = _upper_bound("max_timeout_ms")
    settings = make_settings(warm_pool_size=0, max_timeout_ms=longest_ms)
    driver = FakeDriver()
    egress = RecordingEgress()
    pools = PoolManager(
        driver, settings=settings, image="sha256:img", egress_enabled=True, create_rate=1e6
    )
    service = ExecutionService(driver=driver, pools=pools, egress=egress, settings=settings)
    request = make_request(
        kind=executor_pb2.EXECUTION_KIND_FUNCTION,
        allowed_domains=[DOMAIN],
        limits=executor_pb2.ExecutionLimits(timeout_ms=longest_ms, memory_mb=256),
    )
    started = time.time()
    try:
        response = await service.execute(validate_request(request, settings))
    finally:
        await pools.close()
    assert response.status == SUCCEEDED
    assert egress.grants[0].expires_at - started <= GRANT_TTL_MAX_SECONDS


async def test_egress_execution_uses_the_egress_pool(harness: Harness) -> None:
    await harness.run()
    config = harness.driver.created[0]
    assert config["Labels"][POOL_LABEL] == "runc-egress/256"
    assert config["HostConfig"]["Binds"] == ["/run/agent-egress/sandbox.sock:/run/egress.sock:ro"]


async def test_execution_without_domains_neither_registers_nor_gets_proxy_env(
    harness: Harness,
) -> None:
    response = await harness.run(kind=executor_pb2.EXECUTION_KIND_CODE, allowed_domains=[])
    assert response.status == SUCCEEDED
    assert harness.egress.grants == []
    assert harness.egress.revoked == []
    request = json.loads(harness.driver.requests[0])
    assert request["env"] == {"API_KEY": SECRET}
    assert request["egress"] is False
    assert "Binds" not in harness.driver.created[0]["HostConfig"]


async def test_revoked_after_the_container_is_removed(harness: Harness) -> None:
    await harness.run()
    assert harness.egress.revoked == [harness.egress.grants[0].execution_id]
    assert harness.egress.containers_at_revoke == [0]


async def test_unavailable_proxy_fails_before_registering_or_creating() -> None:
    item = _harness(egress=RecordingEgress(up=False))
    response = await item.run()
    assert response.error_code == "SANDBOX_ERROR"
    assert item.egress.grants == []
    assert item.driver.created == []
    await item.pools.close()


async def test_register_failure_is_sandbox_error_and_still_revoked() -> None:
    item = _harness(egress=RecordingEgress(register_error=EgressError("代理拒绝了登记")))
    response = await item.run()
    assert response.error_code == "SANDBOX_ERROR"
    assert item.driver.created == []
    assert item.egress.revoked == [item.egress.grants[0].execution_id]
    await item.pools.close()


@pytest.mark.parametrize(
    ("run", "code"),
    [
        (FakeRun(stdout=failure_frame("CODE_ERROR", "boom")), "CODE_ERROR"),
        (FakeRun(hang=True), "TIMEOUT"),
        (FakeRun(stdout=b"garbage"), "RUNNER_ERROR"),
        (FakeRun(stdout=success_frame({}), exit_code=137, oom_killed=True), "MEMORY_LIMIT"),
    ],
)
async def test_revoked_on_every_failure(run: FakeRun, code: str) -> None:
    item = _harness(lambda _: run)
    response = await item.run(limits=executor_pb2.ExecutionLimits(timeout_ms=50, memory_mb=256))
    assert response.error_code == code
    assert item.egress.revoked == [item.egress.grants[0].execution_id]
    await item.pools.close()


async def test_revoked_when_the_container_cannot_start(harness: Harness) -> None:
    harness.driver.fail["create"] = DriverError("create", "boom")
    response = await harness.run()
    assert response.error_code == "SANDBOX_ERROR"
    assert harness.egress.revoked == [harness.egress.grants[0].execution_id]
    del harness.driver.fail["create"]


async def test_revoked_when_the_caller_is_cancelled() -> None:
    item = _harness(lambda _: FakeRun(hang=True))
    task = asyncio.create_task(
        item.run(limits=executor_pb2.ExecutionLimits(timeout_ms=30_000, memory_mb=256))
    )
    await item.driver.until(lambda: len(item.driver.requests) == 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(item.egress.revoked_event.wait(), WAIT_S)
    assert item.egress.revoked == [item.egress.grants[0].execution_id]
    await item.pools.settle()
    assert item.driver.containers == {}
    await item.pools.close()


async def test_revoke_failure_is_logged_and_the_response_kept(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="app")
    item = _harness(egress=RecordingEgress(revoke_error=EgressError("控制连接出错")))
    response = await item.run()
    assert response.status == SUCCEEDED
    assert "撤销出网授权失败" in caplog.text
    assert item.egress.grants[0].token not in caplog.text
    await item.pools.close()


async def test_response_is_redacted_before_returning() -> None:
    item = _harness(_echo_everything)
    response = await item.run()
    token = item.token
    assert response.status == SUCCEEDED
    assert json.loads(response.output_json) == {MARKER: MARKER, "nested": [f"t={MARKER}"]}
    assert response.stdout.text == MARKER
    assert response.stderr.text == f"key={MARKER}"
    assert token not in response.SerializeToString().decode("utf-8", "replace")
    await item.pools.close()


async def test_failure_text_is_redacted_and_error_type_kept() -> None:
    def fail_with_token(request: dict[str, object]) -> FakeRun:
        token = _token_of(request)
        frame = json.loads(failure_frame("CODE_ERROR", f"bad {token}", error_type="KeyError"))
        frame["error"]["traceback"] = f"KeyError: {SECRET}\n"
        return FakeRun(stdout=json.dumps(frame).encode())

    item = _harness(fail_with_token)
    response = await item.run()
    assert response.error_code == "CODE_ERROR"
    assert response.error_type == "KeyError"
    assert response.error_message == f"bad {MARKER}"
    assert response.error_traceback == f"KeyError: {MARKER}\n"
    await item.pools.close()


async def test_error_type_is_empty_for_other_errors() -> None:
    item = _harness(lambda _: FakeRun(hang=True))
    response = await item.run(limits=executor_pb2.ExecutionLimits(timeout_ms=50, memory_mb=256))
    assert response.error_code == "TIMEOUT"
    assert response.error_type == ""
    await item.pools.close()
