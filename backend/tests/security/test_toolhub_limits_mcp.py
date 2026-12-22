"""MCP 响应的大小与形状上限（docs/design/toolhub-v1.md 4.1、4.4、13）。

- 响应体超过上限（声明了 Content-Length 的提前拒、分块的读到超限即断）和 SSE 单个事件超限都是
  too_large，连接池之后还能用；上限在测试里调小，只会更严；
- 过深、过大的 inputSchema 在发现时跳过并给出 definition_skipped 提示，不会卡住；
  pattern 不在发现时求值，灾难性回溯的正则也不会拖住同步。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.toolhub.admin.tools_connect import DiscoveryError, connection_from_input, discover
from app.toolhub.mcp.client_pool import McpClientPool
from app.toolhub.mcp.contracts import McpEndpoint, McpToolCall
from app.toolhub.schemas.tools import NoAuthIn
from tests.helpers.toolhub_mcp_server import FakeMcpServer, Rule, loopback_target

pytestmark = pytest.mark.security

RESPONSE_LIMIT = 64 * 1024
SSE_EVENT_LIMIT = 16 * 1024
DEPTH = 40  # 超过 32 层，但没到 JSON 解析器的嵌套上限
ABSURD_DEPTH = 400
DISCOVERY_DEADLINE_SECONDS = 10
JSON_HEADERS = [(b"content-type", b"application/json")]
SSE_HEADERS = [(b"content-type", b"text/event-stream")]


@pytest.fixture
def strict_settings(test_settings: Settings) -> Settings:
    return test_settings.model_copy(
        update={
            "toolhub_mcp_max_response_bytes": RESPONSE_LIMIT,
            "toolhub_mcp_max_sse_event_bytes": SSE_EVENT_LIMIT,
        }
    )


@pytest.fixture
async def pool(strict_settings: Settings) -> AsyncIterator[McpClientPool]:
    created = McpClientPool(strict_settings)
    try:
        yield created
    finally:
        await created.aclose()


def _endpoint(fake: FakeMcpServer) -> McpEndpoint:
    return McpEndpoint(
        tool_id="tool_limits",
        tool_version=1,
        server_url=fake.url,
        auth_headers=(),
        credential_fingerprint="fp",
        protocol_version=None,
        server_discovery=None,
        target=loopback_target(fake.url),
        secrets=(),
    )


def _call() -> McpToolCall:
    return McpToolCall("echo", {"text": "hi"}, "key-1", 5.0, None, True)


def _result_body(size: int) -> bytes:
    result = {"content": [{"type": "text", "text": "x" * size}]}
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode()


@pytest.mark.parametrize("chunks", [1, 16])
async def test_oversized_response_body_is_too_large(pool: McpClientPool, chunks: int) -> None:
    body = _result_body(RESPONSE_LIMIT * 2)
    rule = Rule(200, "tools/call", body=body, headers=list(JSON_HEADERS), chunks=chunks, once=True)
    async with FakeMcpServer() as fake:
        fake.rules.append(rule)
        outcome = await pool.call_tool(_endpoint(fake), _call())
        assert outcome.failure == "too_large"
        assert outcome.result.error_code == "TOOL_FAILED"
        retried = await pool.call_tool(_endpoint(fake), _call())
    assert retried.failure is None


async def test_oversized_sse_event_is_too_large(pool: McpClientPool) -> None:
    event = b"event: message\ndata: " + _result_body(SSE_EVENT_LIMIT * 2) + b"\n\n"
    rule = Rule(200, "tools/call", body=event, headers=list(SSE_HEADERS), chunks=8, once=True)
    async with FakeMcpServer() as fake:
        fake.rules.append(rule)
        outcome = await pool.call_tool(_endpoint(fake), _call())
    assert outcome.failure == "too_large"


def _listed(tools: list[dict[str, Any]]) -> dict[str, Any]:
    """2026-07-28 的 tools/list 结果：除了 tools 还要带缓存字段和 resultType。"""
    return {"tools": tools, "resultType": "complete", "ttlMs": 0, "cacheScope": "private"}


def _nested(depth: int) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string"}
    for _ in range(depth):
        schema = {"type": "object", "properties": {"x": schema}}
    return schema


async def test_hostile_schemas_are_skipped_or_kept_as_data_without_hanging(
    test_settings: Settings,
) -> None:
    redos = {
        "type": "object",
        "properties": {"q": {"type": "string", "pattern": "^(a+)+$", "default": "a" * 40 + "!"}},
    }
    huge = {
        "type": "object",
        "properties": {
            f"p{index}": {"type": "string", "description": "d" * 100} for index in range(1000)
        },
    }
    tools = [
        {"name": "deep", "inputSchema": _nested(DEPTH)},
        {"name": "huge", "inputSchema": huge},
        {"name": "regex", "inputSchema": redos},
        {"name": "plain", "inputSchema": {"type": "object"}},
    ]
    # SDK 的服务端不肯发这样的定义：由中间件原样回 tools/list，模拟不守规矩的服务
    listed = Rule(200, "tools/list", rpc_result=_listed(tools))
    async with FakeMcpServer() as fake:
        fake.rules.append(listed)
        connection = connection_from_input(SecretStr(fake.url), NoAuthIn(kind="none"))
        async with asyncio.timeout(DISCOVERY_DEADLINE_SECONDS):
            discovery = await discover(connection, test_settings, target=loopback_target(fake.url))
    listing = discovery.listing
    assert [op.name for op in listing.operations] == ["regex", "plain"]
    skipped = {
        warning["params"]["operation"]: warning["params"]["reason"]
        for warning in listing.warnings
        if warning["code"] == "definition_skipped"
    }
    assert skipped == {"deep": "schema_too_deep", "huge": "schema_too_large"}


async def test_absurdly_nested_listing_fails_fast_as_a_protocol_error(
    test_settings: Settings,
) -> None:
    """嵌套深到 JSON 解析器都不收的列表：整体按协议错误失败，不会卡住或撑爆栈。"""
    listed = Rule(
        200,
        "tools/list",
        rpc_result=_listed([{"name": "x", "inputSchema": _nested(ABSURD_DEPTH)}]),
    )
    async with FakeMcpServer() as fake:
        fake.rules.append(listed)
        connection = connection_from_input(SecretStr(fake.url), NoAuthIn(kind="none"))
        async with asyncio.timeout(DISCOVERY_DEADLINE_SECONDS):
            with pytest.raises(DiscoveryError) as caught:
                await discover(connection, test_settings, target=loopback_target(fake.url))
    assert caught.value.failure == "protocol"
