"""MCP 客户端对真实的 MCP 服务（SDK 的服务端起在本地端口上，docs/design/toolhub-v1.md 4.1–4.5）。

不连数据库：发现（2026-07-28 与 2025-11-25 两代、分页），连接池的调用（幂等键放进 _meta、结果转换、
脱敏、isError、未知工具要求重同步、超时、取消、input_required、x-mcp-header 的 HeaderMismatch 重发、
会话失效重建、认证失败、5xx、跨源重定向、连不上）。注册、同步落库见 test_toolhub_tools_pg.py。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterable
from typing import Any

import pytest
from mcp_types import CallToolResult, InputRequiredResult, TextContent
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS, MODERN_PROTOCOL_VERSIONS
from pydantic import SecretStr

from app.core.config import Settings
from app.toolhub.admin.tools_connect import (
    Connection,
    Discovery,
    DiscoveryError,
    connection_from_input,
    discover,
)
from app.toolhub.enums import AuthKind
from app.toolhub.mcp.client_pool import McpClientPool
from app.toolhub.mcp.contracts import McpCallOutcome, McpEndpoint, McpToolCall
from app.toolhub.schemas.tools import BearerAuthIn, NoAuthIn, ToolAuthIn
from tests.helpers.toolhub_mcp_server import FakeMcpServer, FakeTool, Rule, loopback_target

pytestmark = pytest.mark.integration

IDEMPOTENCY_META_KEY = "agent-platform/idempotency-key"
TOKEN = "tok-secret-0123456789"
REGION_SCHEMA = {
    "type": "object",
    "properties": {"region": {"type": "string", "x-mcp-header": "Region"}},
    "required": ["region"],
}


@pytest.fixture
async def pool(test_settings: Settings) -> AsyncIterator[McpClientPool]:
    created = McpClientPool(test_settings)
    try:
        yield created
    finally:
        await created.aclose()


def _bearer(token: str) -> BearerAuthIn:
    return BearerAuthIn(kind="bearer", token=SecretStr(token))


async def _discover(
    fake: FakeMcpServer, settings: Settings, auth: ToolAuthIn | None = None
) -> Discovery:
    connection = connection_from_input(SecretStr(fake.url), auth or NoAuthIn(kind="none"))
    return await discover(connection, settings, target=loopback_target(fake.url))


def _endpoint(
    fake: FakeMcpServer,
    *,
    discovery: Discovery | None = None,
    headers: Iterable[tuple[str, str]] = (),
    secrets: tuple[str, ...] = (),
    version: int = 1,
) -> McpEndpoint:
    facts = discovery.facts if discovery is not None else None
    return McpEndpoint(
        tool_id="tool_fake",
        tool_version=version,
        server_url=fake.url,
        auth_headers=tuple(headers),
        credential_fingerprint="fp",
        protocol_version=facts.protocol_version if facts is not None else None,
        server_discovery=facts.server_discovery if facts is not None else None,
        target=loopback_target(fake.url),
        secrets=secrets,
    )


def _call(
    name: str = "echo", *, timeout: float = 5.0, side_effect: bool = True, **arguments: Any
) -> McpToolCall:
    return McpToolCall(
        name=name,
        arguments=arguments,
        idempotency_key="run_1:node_1:0",
        read_timeout_seconds=timeout,
        output_schema=None,
        side_effect=side_effect,
    )


def _text(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(text=text)])


async def _succeeded(outcome: McpCallOutcome) -> dict[str, Any]:
    assert outcome.failure is None, outcome.result.error_message
    assert outcome.result.status == "succeeded"
    loaded: dict[str, Any] = json.loads(outcome.result.text)
    return loaded


# ---------------------------------------------------------------- 发现


async def test_discovery_on_a_modern_server_walks_every_page(test_settings: Settings) -> None:
    tools = [FakeTool(f"op_{index}", read_only=index % 2 == 0) for index in range(5)]
    async with FakeMcpServer(tools=tools, page_size=2) as fake:
        discovery = await _discover(fake, test_settings)
    facts = discovery.facts
    assert facts.protocol_version in MODERN_PROTOCOL_VERSIONS
    assert facts.server_discovery is not None
    assert facts.server_info is not None and facts.server_info["name"] == "fake-mcp"
    operations = discovery.listing.operations
    assert [op.name for op in operations] == [f"op_{index}" for index in range(5)]
    assert [op.side_effect for op in operations] == [False, True, False, True, False]
    assert fake.count("tools/list") == 3


async def test_discovery_falls_back_to_the_handshake_on_a_legacy_server(
    test_settings: Settings,
) -> None:
    async with FakeMcpServer(legacy_only=True) as fake:
        discovery = await _discover(fake, test_settings)
    assert discovery.facts.protocol_version in HANDSHAKE_PROTOCOL_VERSIONS
    assert discovery.facts.server_discovery is None
    assert fake.count("server/discover") == 1
    assert fake.count("initialize") == 1
    assert [op.name for op in discovery.listing.operations] == ["echo"]


async def test_discovery_sends_the_credentials_and_reports_auth_failures(
    test_settings: Settings,
) -> None:
    async with FakeMcpServer(required_authorization=f"Bearer {TOKEN}") as fake:
        ok = await _discover(fake, test_settings, auth=_bearer(TOKEN))
        assert [op.name for op in ok.listing.operations] == ["echo"]
        with pytest.raises(DiscoveryError) as caught:
            await _discover(fake, test_settings, auth=_bearer("wrong-token-x"))
    assert caught.value.failure == "auth"
    assert TOKEN not in str(caught.value)


async def test_discovery_of_a_stopped_server_is_a_connection_failure(
    test_settings: Settings,
) -> None:
    async with FakeMcpServer() as fake:
        url = fake.url
    connection = Connection(url=url, auth_kind=AuthKind.NONE, header_names=(), secret=None)
    with pytest.raises(DiscoveryError) as caught:
        await discover(connection, test_settings, target=loopback_target(url))
    assert caught.value.failure == "connection"


# ---------------------------------------------------------------- 调用


async def test_call_carries_the_idempotency_key_and_redacts_secrets(
    test_settings: Settings, pool: McpClientPool
) -> None:
    async with FakeMcpServer() as fake:
        discovery = await _discover(fake, test_settings)
        endpoint = _endpoint(fake, discovery=discovery, secrets=(TOKEN,))
        outcome = await pool.call_tool(endpoint, _call(text=f"echo {TOKEN}"))
        assert await _succeeded(outcome) == {"text": "echo ***REDACTED***"}
        (params,) = fake.calls
    assert params.meta is not None
    assert dict(params.meta).get(IDEMPOTENCY_META_KEY) == "run_1:node_1:0"
    assert fake.count("server/discover") == 1  # 带着 prior_discover 连，不再探测


async def test_connections_are_reused_and_rebuilt_when_the_tool_version_changes(
    test_settings: Settings, pool: McpClientPool
) -> None:
    async with FakeMcpServer(legacy_only=True) as fake:
        discovery = await _discover(fake, test_settings)
        for _ in range(3):
            await _succeeded(await pool.call_tool(_endpoint(fake, discovery=discovery), _call()))
        assert fake.count("initialize") == 2  # 发现一次，连接池一次
        await _succeeded(
            await pool.call_tool(_endpoint(fake, discovery=discovery, version=2), _call())
        )
        assert fake.count("initialize") == 3


async def test_is_error_is_a_tool_failure_with_the_server_text(
    test_settings: Settings, pool: McpClientPool
) -> None:
    async def broken(arguments: dict[str, Any]) -> CallToolResult:
        return CallToolResult(content=[TextContent(text=f"库存服务挂了 {TOKEN}")], is_error=True)

    async with FakeMcpServer(tools=[FakeTool("stock", handler=broken)]) as fake:
        endpoint = _endpoint(fake, secrets=(TOKEN,))
        outcome = await pool.call_tool(endpoint, _call("stock"))
    assert outcome.failure == "tool"
    assert outcome.result.status == "failed"
    assert outcome.result.error_code == "TOOL_FAILED"
    assert outcome.result.error_message is not None
    assert "库存服务挂了" in outcome.result.error_message
    assert TOKEN not in outcome.result.error_message
    assert outcome.resync is False


async def test_unknown_tool_asks_for_a_resync(test_settings: Settings, pool: McpClientPool) -> None:
    async with FakeMcpServer() as fake:
        outcome = await pool.call_tool(_endpoint(fake), _call("gone"))
    assert outcome.failure == "protocol"
    assert outcome.resync is True


async def test_structured_content_is_checked_against_the_reviewed_schema(
    test_settings: Settings, pool: McpClientPool
) -> None:
    async def weather(arguments: dict[str, Any]) -> CallToolResult:
        return CallToolResult(content=[], structured_content={"temp": "hot"})

    schema = {"type": "object", "properties": {"temp": {"type": "number"}}}
    async with FakeMcpServer(tools=[FakeTool("weather", handler=weather)]) as fake:
        call = McpToolCall("weather", {}, "k", 5.0, schema, False)
        outcome = await pool.call_tool(_endpoint(fake), call)
    assert outcome.failure == "output_invalid"


async def test_timeout_leaves_the_pool_usable(test_settings: Settings, pool: McpClientPool) -> None:
    async def slow(arguments: dict[str, Any]) -> CallToolResult:
        await asyncio.sleep(float(arguments["seconds"]))
        return _text("{}")

    async with FakeMcpServer(tools=[FakeTool("slow", handler=slow)]) as fake:
        endpoint = _endpoint(fake)
        outcome = await pool.call_tool(endpoint, _call("slow", timeout=0.3, seconds=3))
        assert outcome.failure == "timeout"
        assert outcome.result.status == "timeout"
        assert outcome.result.error_code == "TOOL_TIMEOUT"
        await _succeeded(await pool.call_tool(endpoint, _call("slow", seconds=0)))


async def test_cancelling_a_call_propagates_and_leaves_the_pool_usable(
    test_settings: Settings, pool: McpClientPool
) -> None:
    started = asyncio.Event()

    async def slow(arguments: dict[str, Any]) -> CallToolResult:
        if arguments["seconds"]:
            started.set()
        await asyncio.sleep(float(arguments["seconds"]))
        return _text("{}")

    async with FakeMcpServer(tools=[FakeTool("slow", handler=slow)]) as fake:
        endpoint = _endpoint(fake)
        task = asyncio.create_task(pool.call_tool(endpoint, _call("slow", seconds=30)))
        async with asyncio.timeout(5):
            await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await _succeeded(await pool.call_tool(endpoint, _call("slow", seconds=0)))


async def test_input_required_is_not_supported(
    test_settings: Settings, pool: McpClientPool
) -> None:
    async def ask(arguments: dict[str, Any]) -> InputRequiredResult:
        return InputRequiredResult(request_state="need-more")

    async with FakeMcpServer(tools=[FakeTool("ask", handler=ask)]) as fake:
        outcome = await pool.call_tool(_endpoint(fake), _call("ask"))
    assert outcome.failure == "input_required"


async def test_header_mismatch_is_resent_once_after_relisting(
    test_settings: Settings, pool: McpClientPool
) -> None:
    tools = [FakeTool("route", input_schema=REGION_SCHEMA)]
    async with FakeMcpServer(tools=tools) as fake:
        outcome = await pool.call_tool(_endpoint(fake), _call("route", region="eu"))
        assert await _succeeded(outcome) == {"region": "eu"}
        sent = fake.headers_of("tools/call")
    assert len(sent) == 2
    assert "mcp-param-region" not in sent[0]
    assert sent[1]["mcp-param-region"] == "eu"
    assert fake.count("tools/list") == 1


async def test_expired_legacy_session_is_rebuilt_once(
    test_settings: Settings, pool: McpClientPool
) -> None:
    async with FakeMcpServer(legacy_only=True) as fake:
        discovery = await _discover(fake, test_settings)
        endpoint = _endpoint(fake, discovery=discovery)
        await _succeeded(await pool.call_tool(endpoint, _call()))
        fake.rules.append(Rule(status=404, rpc_method="tools/call", once=True))
        await _succeeded(await pool.call_tool(endpoint, _call()))
        assert fake.count("initialize") == 3  # 发现一次，连接池建了两次
        assert fake.count("tools/call") == 3


async def test_auth_failure_and_server_errors_are_classified(
    test_settings: Settings, pool: McpClientPool
) -> None:
    async with FakeMcpServer(required_authorization=f"Bearer {TOKEN}") as fake:
        denied = await pool.call_tool(_endpoint(fake), _call())
        assert denied.failure == "auth"
        endpoint = _endpoint(fake, headers=[("Authorization", f"Bearer {TOKEN}")], version=2)
        fake.rules.append(Rule(status=503, rpc_method="tools/call", once=True))
        failed = await pool.call_tool(endpoint, _call())
        assert failed.failure == "server"
        await _succeeded(await pool.call_tool(endpoint, _call()))


async def test_cross_origin_redirect_is_not_followed(
    test_settings: Settings, pool: McpClientPool
) -> None:
    location = b"http://169.254.169.254/latest/meta-data"
    rule = Rule(status=307, rpc_method="tools/call", headers=[(b"location", location)])
    async with FakeMcpServer() as fake:
        fake.rules.append(rule)
        outcome = await pool.call_tool(_endpoint(fake), _call())
    assert outcome.failure == "protocol"
    assert "169.254" not in (outcome.result.error_message or "")


async def test_stopped_server_is_a_connection_failure(
    test_settings: Settings, pool: McpClientPool
) -> None:
    async with FakeMcpServer() as fake:
        endpoint = _endpoint(fake)
    outcome = await pool.call_tool(endpoint, _call(side_effect=False))
    assert outcome.failure == "connection"
    assert outcome.result.error_code == "TOOL_FAILED"
