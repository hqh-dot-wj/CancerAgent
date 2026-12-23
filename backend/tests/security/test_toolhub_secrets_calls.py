"""调用时的密钥处理（docs/design/toolhub-v1.md 2.6、4.4、4.5、5.4、第 10 节）。

- 密文带 AAD：把一行的密文抄到另一行（别的工具、别的绑定、别的 HTTP 凭据）解不开，调用直接失败，
  不会拿着别人的凭据去请求；
- 工具、HTTP 服务回显的凭据和服务地址里的密钥段，在结果、last_call_error、日志里都换成
  ***REDACTED***；
- 审计 summary 只有参数的键名，不放参数值、凭据、完整地址。
"""

from __future__ import annotations

import logging

import httpx
import pytest

from app.core.config import Settings
from app.core.crypto import REDACTED
from app.toolhub.enums import AuthKind, CredentialMode
from app.toolhub.execution.rows import HttpCredentialRow
from app.toolhub.service import HttpCall
from tests.helpers.toolhub_execution_fakes import (
    HTTP_TOKEN,
    PUBLIC_IP,
    SERVER_URL,
    TOKEN,
    Harness,
    build_harness,
    failed,
    resolving,
    succeeded,
)

pytestmark = pytest.mark.security

URL_SECRET = "server-url-secret-123"
PATH_SECRET = "p" * 24
BINDING_SECRET = "binding-secret-value-0987"


@pytest.fixture
def harness(test_settings: Settings) -> Harness:
    return build_harness(test_settings)


def _bound(harness: Harness, **tool: object) -> tuple[object, object]:
    row = harness.world.add_tool(**tool)
    harness.world.add_operation(row, "op", side_effect=True)
    binding = harness.world.add_binding(row, operations=["op"])
    return row, binding


# ---------------------------------------------------------------- AAD


async def test_url_ciphertext_copied_from_other_tool(harness: Harness) -> None:
    first, _ = _bound(harness)
    second, binding = _bound(harness, url="https://mcp.example.com/other")
    second.server_url_enc = first.server_url_enc

    result = await harness.service.call_operation(binding.id, "op", {}, harness.ctx(confirmed=True))

    assert result.error_code == "TOOL_UNAVAILABLE"
    assert harness.caller.calls == []


async def test_tool_secret_copied_from_other_tool(harness: Harness) -> None:
    first, _ = _bound(harness)
    second, binding = _bound(harness, secret="another-token-1234567")
    second.secret_enc = first.secret_enc

    result = await harness.service.call_operation(binding.id, "op", {}, harness.ctx(confirmed=True))

    assert result.error_code == "TOOL_UNAVAILABLE"
    assert harness.caller.calls == []


async def test_binding_secret_copied_from_other_binding(harness: Harness) -> None:
    tool = harness.world.add_tool(credential_mode=CredentialMode.PER_BINDING.value, secret=None)
    harness.world.add_operation(tool, "op")
    owner = harness.world.add_binding(tool, operations=["op"], secret=BINDING_SECRET)
    thief = harness.world.add_binding(tool, operations=["op"], secret="placeholder-123456")
    thief.secret_enc = owner.secret_enc

    result = await harness.service.call_operation(thief.id, "op", {}, harness.ctx())

    assert result.error_code == "TOOL_UNAVAILABLE"
    assert harness.caller.calls == []


async def test_http_credential_copied_from_other_row(test_settings: Settings) -> None:
    requests: list[httpx.Request] = []
    harness = build_harness(
        test_settings,
        transport=httpx.MockTransport(lambda r: requests.append(r) or httpx.Response(200)),
        target_check=resolving({"api.example.com": [PUBLIC_IP]}),
    )
    harness.world.add_rule("api.example.com")
    real = harness.world.add_credential()
    fake = harness.world.add_credential(secret="other")
    harness.world.credentials[fake.id] = HttpCredentialRow(
        id=fake.id,
        agent_id=fake.agent_id,
        kind=fake.kind,
        header_name=None,
        secret_enc=real.secret_enc,
        allowed_origin=fake.allowed_origin,
    )
    call = HttpCall(
        method="GET",
        url="https://api.example.com/x",
        query=(),
        headers=(),
        body=None,
        body_kind="none",
        credential_id=fake.id,
        timeout_ms=10_000,
    )

    result = await harness.service.http_request(call, harness.ctx())

    assert result.error_code == "HTTP_FAILED"
    assert requests == []


# ---------------------------------------------------------------- 回显脱敏


async def test_echoed_secrets_are_redacted_everywhere(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    tool, binding = _bound(
        harness, url=f"https://mcp.example.com/{PATH_SECRET}/mcp?key={URL_SECRET}"
    )
    echo = f"{TOKEN} {URL_SECRET} {PATH_SECRET}"
    harness.caller.outcomes.append(failed("auth", message=f"401: {echo}"))
    harness.caller.outcomes.append(succeeded(echo, {"nested": {"t": TOKEN}, "items": [URL_SECRET]}))

    caplog.set_level(logging.DEBUG)
    ctx = harness.ctx(confirmed=True)
    bad = await harness.service.call_operation(binding.id, "op", {"q": TOKEN}, ctx)
    good = await harness.service.call_operation(binding.id, "op", {}, ctx)

    for secret in (TOKEN, URL_SECRET, PATH_SECRET):
        assert secret not in (bad.error_message or "")
        assert secret not in good.text
        assert secret not in str(good.data)
        assert all(secret not in note for _, note, _ in harness.world.call_errors)
        assert secret not in caplog.text
        assert all(secret not in str(row.summary) for row in harness.audit.detached_rows)
    assert good.data == {"nested": {"t": REDACTED}, "items": [REDACTED]}
    assert harness.world.call_errors and REDACTED in harness.world.call_errors[0][1]
    assert tool.id in {row.resource_id for row in harness.audit.detached_rows}


async def test_endpoint_carries_every_secret_to_redact(harness: Harness) -> None:
    url = f"https://mcp.example.com/{PATH_SECRET}/mcp?key={URL_SECRET}"
    secret = '{"X-Api-Key":"header-key-value-1234","X-Tenant":"tenant-value-5678"}'
    _, binding = _bound(
        harness,
        url=url,
        auth_kind=AuthKind.HEADERS.value,
        auth_header_names=["X-Api-Key", "X-Tenant"],
        secret=secret,
    )

    await harness.service.call_operation(binding.id, "op", {}, harness.ctx(confirmed=True))

    ((endpoint, _),) = harness.caller.calls
    for value in ("header-key-value-1234", "tenant-value-5678", URL_SECRET, PATH_SECRET):
        assert value in endpoint.secrets
    assert endpoint.server_url == url
    assert SERVER_URL not in endpoint.secrets


async def test_audit_summary_has_only_argument_keys(harness: Harness) -> None:
    _, binding = _bound(harness)

    arguments = {"password": "hunter2-value", "card": "4111111111111111"}
    await harness.service.call_operation(binding.id, "op", arguments, harness.ctx(confirmed=True))

    (row,) = harness.audit.detached_rows
    text = str(row.summary)
    assert row.summary["argument_keys"] == ["card", "password"]
    assert "hunter2-value" not in text and "4111111111111111" not in text
    assert "mcp.example.com" not in text


async def test_http_response_echo_is_redacted(test_settings: Settings) -> None:
    def echo(request: httpx.Request) -> httpx.Response:
        auth = request.headers["authorization"]
        return httpx.Response(
            500, text=f"bad token {auth}", headers={"WWW-Authenticate": auth, "Set-Cookie": "s=1"}
        )

    harness = build_harness(
        test_settings,
        transport=httpx.MockTransport(echo),
        target_check=resolving({"api.example.com": [PUBLIC_IP]}),
    )
    harness.world.add_rule("api.example.com")
    credential = harness.world.add_credential()
    call = HttpCall(
        method="GET",
        url="https://api.example.com/x",
        query=(),
        headers=(),
        body=None,
        body_kind="none",
        credential_id=credential.id,
        timeout_ms=10_000,
    )

    result = await harness.service.http_request(call, harness.ctx())

    assert result.status_code == 500
    assert HTTP_TOKEN not in result.body
    assert HTTP_TOKEN not in str(result.headers)
    assert "set-cookie" not in result.headers


async def test_basic_credential_redacts_password_and_token(test_settings: Settings) -> None:
    def echo(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=request.headers["authorization"])

    harness = build_harness(
        test_settings,
        transport=httpx.MockTransport(echo),
        target_check=resolving({"api.example.com": [PUBLIC_IP]}),
    )
    harness.world.add_rule("api.example.com")
    credential = harness.world.add_credential(
        kind="basic", secret='{"username":"svc","password":"pw-secret-value-1"}'
    )
    call = HttpCall(
        method="GET",
        url="https://api.example.com/x",
        query=(),
        headers=(),
        body=None,
        body_kind="none",
        credential_id=credential.id,
        timeout_ms=10_000,
    )

    result = await harness.service.http_request(call, harness.ctx())

    assert result.body == f"Basic {REDACTED}"
