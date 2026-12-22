"""api 关停时的收尾（app/toolhub/service.py 的 close_toolhub_service）。

关掉 HTTP 请求节点的客户端；用过本进程共用的 MCP 连接池时一起关掉，之后再取会新建一个。
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.core.config import Settings
from app.toolhub.mcp import client_pool
from app.toolhub.service import HttpCall, close_toolhub_service
from tests.helpers.toolhub_execution_fakes import (
    PUBLIC_IP,
    FakeCaller,
    build_harness,
    resolving,
)

pytestmark = pytest.mark.unit


class ClosingTransport(httpx.MockTransport):
    def __init__(self) -> None:
        super().__init__(lambda _request: httpx.Response(200, json={"ok": True}))
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1


async def test_close_takes_down_the_http_client(test_settings: Settings) -> None:
    transport = ClosingTransport()
    harness = build_harness(
        test_settings,
        transport=transport,
        target_check=resolving({"api.example.com": [PUBLIC_IP]}),
    )
    harness.world.add_rule("api.example.com")
    call = HttpCall(
        method="GET",
        url="https://api.example.com/x",
        query=(),
        headers=(),
        body=None,
        body_kind="none",
        credential_id=None,
        timeout_ms=10_000,
    )
    assert (await harness.service.http_request(call, harness.ctx())).status == "succeeded"

    await close_toolhub_service(SimpleNamespace())
    await close_toolhub_service(SimpleNamespace(toolhub_service=harness.service))

    assert transport.closed == 1


async def test_the_shared_pool_is_rebuilt_after_closing(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client_pool, "_SHARED", {})
    first = client_pool.shared_client_pool(test_settings)

    await client_pool.close_shared_client_pool()
    await client_pool.close_shared_client_pool()

    assert client_pool.shared_client_pool(test_settings) is not first
    await client_pool.close_shared_client_pool()


class ClosingPool(FakeCaller):
    closed = 0

    async def aclose(self) -> None:
        self.closed += 1


async def test_close_takes_down_the_shared_pool_the_service_used(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    pools: list[ClosingPool] = []

    def new_pool(_settings: Settings) -> ClosingPool:
        pools.append(ClosingPool())
        return pools[-1]

    monkeypatch.setattr(client_pool, "_SHARED", {})
    monkeypatch.setattr(client_pool, "McpClientPool", new_pool)
    harness = build_harness(test_settings, shared_pool=True)
    tool = harness.world.add_tool()
    harness.world.add_operation(tool, "search", input_schema={"type": "object"})
    binding = harness.world.add_binding(tool, operations=["search"])

    result = await harness.service.call_operation(binding.id, "search", {}, harness.ctx())
    await close_toolhub_service(SimpleNamespace(toolhub_service=harness.service))

    assert result.status == "succeeded"
    assert [(len(pool.calls), pool.closed) for pool in pools] == [(1, 1)]
    assert client_pool._SHARED == {}
