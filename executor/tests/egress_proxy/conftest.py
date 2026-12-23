"""代理 linux 测试的夹具：测试上游、日志、按需起停的代理。

代理的两个 socket 建在 tmp_path 下；测完按起的顺序停掉，socket 文件随之删掉。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path

import pytest

from app.egress_proxy.config import ProxyConfig
from app.egress_proxy.control import ControlHandler
from app.egress_proxy.policy import AddressPolicy
from app.egress_proxy.protocol import CONTROL_TIMEOUT_SECONDS
from app.egress_proxy.proxy import SandboxProxy, Timeouts
from app.egress_proxy.registry import Limits, Registry
from app.egress_proxy.server import EgressProxy
from tests.egress_proxy.support import Echo, FakeDns, FakeNet, Harness, LogWatch, is_test_public

PROXY_LOGGER = "app.egress_proxy"

type MakeProxy = Callable[..., Awaitable[Harness]]


@pytest.fixture
async def echo() -> AsyncIterator[Echo]:
    upstream = Echo()
    await upstream.start()
    yield upstream
    await upstream.stop()


@pytest.fixture
def logs() -> Iterator[LogWatch]:
    watch = LogWatch()
    logger = logging.getLogger(PROXY_LOGGER)
    level = logger.level
    logger.addHandler(watch)
    logger.setLevel(logging.DEBUG)
    yield watch
    logger.removeHandler(watch)
    logger.setLevel(level)


@pytest.fixture
async def make_proxy(tmp_path: Path, echo: Echo, logs: LogWatch) -> AsyncIterator[MakeProxy]:
    started: list[Harness] = []

    async def make(
        *,
        limits: Limits | None = None,
        timeouts: Timeouts | None = None,
        read_seconds: float = CONTROL_TIMEOUT_SECONDS,
    ) -> Harness:
        index = len(started)
        config = ProxyConfig(
            sandbox_socket=str(tmp_path / f"sandbox{index}.sock"),
            control_socket=str(tmp_path / f"control{index}.sock"),
        )
        registry = Registry(limits)
        dns, net = FakeDns(), FakeNet(echo.port)
        sandbox = SandboxProxy(
            registry,
            policy=AddressPolicy(is_public=is_test_public),
            resolver=dns,
            connector=net,
            timeouts=timeouts,
        )
        control = ControlHandler(registry, read_seconds=read_seconds)
        proxy = EgressProxy(config, registry=registry, sandbox=sandbox, control=control)
        await proxy.start()
        harness = Harness(proxy=proxy, registry=registry, dns=dns, net=net, echo=echo, logs=logs)
        started.append(harness)
        return harness

    yield make
    for harness in started:
        harness.close_all()
        await harness.proxy.stop()


@pytest.fixture
async def harness(make_proxy: MakeProxy) -> Harness:
    return await make_proxy()
