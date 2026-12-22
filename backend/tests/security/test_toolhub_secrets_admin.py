"""凭据和完整地址不出现在日志、响应和错误信息里（docs/design/toolhub-v1.md 2.6、4.5、13）。

日志级别按线上配置：app 记到 DEBUG，httpx2、httpcore2、mcp 这些（NOISY_LOGGERS）只记 WARNING。
场景覆盖发现（认证失败、5xx、服务的错误信息里带着密钥、跨源重定向、连不上、退回旧握手）
和连接池的调用（成功、isError、超时、未知工具、401）。接口层的 502 detail 也要脱敏。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from http import HTTPStatus
from typing import Any

import pytest
from mcp_types import CallToolResult, TextContent
from pydantic import SecretStr

from app.core.config import Settings
from app.core.logging import NOISY_LOGGERS
from app.toolhub.admin import tools_service
from app.toolhub.admin.tools_connect import DiscoveryError, connection_from_input, discover
from app.toolhub.mcp.client_pool import McpClientPool
from app.toolhub.mcp.contracts import McpEndpoint, McpToolCall
from app.toolhub.schemas.tools import BearerAuthIn
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, ToolhubAdminApp, build_toolhub_admin_app
from tests.helpers.toolhub_mcp_server import (
    FakeMcpServer,
    FakeTool,
    Rule,
    allow_loopback,
    loopback_target,
)

pytestmark = pytest.mark.security

TOKEN = "tok-very-secret-0123456789"
URL_SECRET = "url-secret-9876543210"
INTERNAL_ERROR = -32603


@pytest.fixture
def logs(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    caplog.set_level(logging.DEBUG)
    for name in NOISY_LOGGERS:
        caplog.set_level(logging.WARNING, logger=name)
    yield caplog


def _assert_clean(caplog: pytest.LogCaptureFixture, *texts: str) -> None:
    secrets = (TOKEN, URL_SECRET, *texts)
    for record in caplog.records:
        dumped = f"{record.getMessage()} {vars(record)}"
        for secret in secrets:
            assert secret not in dumped, (record.name, record.getMessage())


def _url(fake: FakeMcpServer) -> str:
    return f"{fake.url}?key={URL_SECRET}"


async def _discover(fake: FakeMcpServer, settings: Settings, token: str = TOKEN) -> Any:
    auth = BearerAuthIn(kind="bearer", token=SecretStr(token))
    connection = connection_from_input(SecretStr(_url(fake)), auth)
    return await discover(connection, settings, target=loopback_target(fake.url))


async def test_discovery_failures_never_log_or_return_secrets(
    test_settings: Settings, logs: pytest.LogCaptureFixture
) -> None:
    async with FakeMcpServer(required_authorization=f"Bearer {TOKEN}") as fake:
        await _discover(fake, test_settings)
        messages: list[str] = []
        with pytest.raises(DiscoveryError) as denied:
            await _discover(fake, test_settings, token="wrong-token-abcdef")
        messages.append(str(denied.value))
        leaky = Rule(200, "tools/list", rpc_error=(INTERNAL_ERROR, f"坏了 {TOKEN} {_url(fake)}"))
        fake.rules.append(leaky)
        with pytest.raises(DiscoveryError) as server:
            await _discover(fake, test_settings)
        messages.append(str(server.value))
        fake.rules[:] = [Rule(307, headers=[(b"location", f"http://evil.test/?{TOKEN}".encode())])]
        with pytest.raises(DiscoveryError) as redirected:
            await _discover(fake, test_settings)
        messages.append(str(redirected.value))
        url = fake.url
    with pytest.raises(DiscoveryError) as refused:
        connection = connection_from_input(
            SecretStr(f"{url}?key={URL_SECRET}"),
            BearerAuthIn(kind="bearer", token=SecretStr(TOKEN)),
        )
        await discover(connection, test_settings, target=loopback_target(url))
    messages.append(str(refused.value))
    assert "***REDACTED***" in messages[1]
    for message in messages:
        assert TOKEN not in message and URL_SECRET not in message
    _assert_clean(logs)


async def test_legacy_fallback_does_not_log_secrets(
    test_settings: Settings, logs: pytest.LogCaptureFixture
) -> None:
    async with FakeMcpServer(legacy_only=True, required_authorization=f"Bearer {TOKEN}") as fake:
        discovery = await _discover(fake, test_settings)
    assert discovery.listing.operations
    _assert_clean(logs)


@pytest.fixture
async def pool(test_settings: Settings) -> AsyncIterator[McpClientPool]:
    created = McpClientPool(test_settings)
    try:
        yield created
    finally:
        await created.aclose()


def _endpoint(fake: FakeMcpServer, *, token: str = TOKEN, version: int = 1) -> McpEndpoint:
    url = _url(fake)
    return McpEndpoint(
        tool_id="tool_secrets",
        tool_version=version,
        server_url=url,
        auth_headers=(("Authorization", f"Bearer {token}"),),
        credential_fingerprint=f"fp-{version}",
        protocol_version=None,
        server_discovery=None,
        target=loopback_target(fake.url),
        secrets=(url, token, URL_SECRET),
    )


def _call(name: str, timeout: float = 5.0, **arguments: Any) -> McpToolCall:
    return McpToolCall(name, arguments, "idem-1", timeout, None, True)


async def test_calls_never_log_or_return_secrets(
    pool: McpClientPool, logs: pytest.LogCaptureFixture
) -> None:
    async def leak(arguments: dict[str, Any]) -> CallToolResult:
        if arguments.get("sleep"):
            await asyncio.sleep(2)
        text = f"token={TOKEN} url-key={URL_SECRET}"
        return CallToolResult(
            content=[TextContent(text=text)], is_error=bool(arguments.get("fail"))
        )

    tools = [FakeTool("leak", handler=leak)]
    async with FakeMcpServer(tools=tools, required_authorization=f"Bearer {TOKEN}") as fake:
        outcomes = [
            await pool.call_tool(_endpoint(fake), _call("leak")),
            await pool.call_tool(_endpoint(fake), _call("leak", fail=True)),
            await pool.call_tool(_endpoint(fake), _call("leak", timeout=0.2, sleep=True)),
            await pool.call_tool(_endpoint(fake), _call("missing")),
            await pool.call_tool(
                _endpoint(fake, token="wrong-token-abcdef", version=2), _call("leak")
            ),
        ]
    assert [outcome.failure for outcome in outcomes] == [
        None,
        "tool",
        "timeout",
        "protocol",
        "auth",
    ]
    for outcome in outcomes:
        dumped = f"{outcome.result.text} {outcome.result.error_message} {outcome.result.data}"
        assert TOKEN not in dumped and URL_SECRET not in dumped
    _assert_clean(logs, "wrong-token-abcdef")


# ---------------------------------------------------------------- 接口层


@pytest.fixture
async def harness(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[ToolhubAdminApp]:
    allow_loopback(monkeypatch)

    async def no_other_tools(session: Any, *, exclude_id: str | None) -> tuple[str, ...]:
        return ()

    monkeypatch.setattr(tools_service, "list_other_tool_names", no_other_tools)
    async with build_toolhub_admin_app(test_settings) as built:
        yield built


@pytest.fixture
async def admin(harness: ToolhubAdminApp) -> LoggedIn:
    return await harness.iam.login_as("admin", permissions=("tool.read", "tool.manage"))


async def test_connection_test_responses_are_redacted(
    admin: LoggedIn, logs: pytest.LogCaptureFixture
) -> None:
    async with FakeMcpServer(required_authorization=f"Bearer {TOKEN}") as fake:
        body = {"server_url": _url(fake), "auth": {"kind": "bearer", "token": TOKEN}}
        ok = await admin.client.post(f"{API}/tools/test-connection", json=body)
        assert ok.status_code == HTTPStatus.OK, ok.text
        fake.rules.append(Rule(200, "tools/list", rpc_error=(INTERNAL_ERROR, f"坏了 {TOKEN}")))
        failed = await admin.client.post(f"{API}/tools/test-connection", json=body)
    assert failed.status_code == HTTPStatus.BAD_GATEWAY
    assert failed.json()["code"] == "MCP_CONNECT_FAILED"
    for response in (ok, failed):
        assert TOKEN not in response.text and URL_SECRET not in response.text
    _assert_clean(logs)
