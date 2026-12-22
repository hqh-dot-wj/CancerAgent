"""出网的 SSRF 防护（docs/design/toolhub-v1.md 5.2–5.4）：HTTP 请求节点和 MCP 调用。

白名单里写了的主机，解析到环回、链路本地、云元数据、没放行的内网照样拒绝；非标准写法的 IP、
localhost、用户名密码、编码过的斜杠一律拒绝；不跟随重定向；走代理时代理的拒绝照样报
HTTP_TARGET_NOT_ALLOWED；core 发送前对钉住的 IP 再校验一次。说明里不带完整地址和 IP。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.core.telemetry import TelemetryManager
from app.toolhub.execution.egress import CheckedTarget
from app.toolhub.service import HttpCall, HttpCallResult
from tests.helpers.toolhub_execution_fakes import (
    PUBLIC_IP,
    Harness,
    build_harness,
    resolving,
)

pytestmark = pytest.mark.security

DNS = {
    "api.example.com": [PUBLIC_IP],
    "loop.example.com": ["127.0.0.1"],
    "meta.example.com": ["169.254.169.254"],
    "mapped.example.com": ["::ffff:169.254.169.254"],
    "intranet.example.com": ["10.0.0.5"],
    "mixed.example.com": [PUBLIC_IP, "10.0.0.5"],
    "aliyun.example.com": ["100.100.100.200"],
    "mcp.example.com": ["127.0.0.1"],
}


class Recorder:
    def __init__(self, response: httpx.Response | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self._response = response

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._response or httpx.Response(200, text="ok")


def _harness(
    settings: Settings, recorder: Recorder, telemetry: TelemetryManager | None = None, **kw: Any
) -> Harness:
    kw.setdefault("target_check", resolving(DNS))
    harness = build_harness(
        settings, transport=httpx.MockTransport(recorder), telemetry=telemetry, **kw
    )
    harness.world.add_rule("*.example.com")
    harness.world.add_rule("127.0.0.1")
    harness.world.add_rule("localhost")
    return harness


def _call(url: str) -> HttpCall:
    return HttpCall(
        method="GET",
        url=url,
        query=(),
        headers=(),
        body=None,
        body_kind="none",
        credential_id=None,
        timeout_ms=10_000,
    )


async def _request(harness: Harness, url: str) -> HttpCallResult:
    return await harness.service.http_request(_call(url), harness.ctx())


@pytest.mark.parametrize(
    "host",
    [
        "loop.example.com",
        "meta.example.com",
        "mapped.example.com",
        "intranet.example.com",
        "mixed.example.com",
        "aliyun.example.com",
    ],
)
async def test_whitelisted_hosts_resolving_to_forbidden_ips(
    test_settings: Settings, host: str
) -> None:
    telemetry = TelemetryManager(test_settings)
    recorder = Recorder()
    harness = _harness(test_settings, recorder, telemetry)

    result = await _request(harness, f"https://{host}/x")

    assert (result.status, result.error_code) == ("failed", "HTTP_TARGET_NOT_ALLOWED")
    assert recorder.requests == []
    message = result.error_message or ""
    assert host not in message and "127.0.0.1" not in message and "10.0.0.5" not in message
    blocked = telemetry.registry.get_sample_value(
        "ap_toolhub_egress_blocked_total", {"reason": "ip"}
    )
    assert blocked == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/x",
        "https://localhost/x",
        "https://2130706433/x",
        "https://0x7f000001/x",
        "https://0177.0.0.1/x",
        "https://127.1/x",
        "https://[::1]/x",
        "https://[::ffff:127.0.0.1]/x",
        "https://169.254.169.254/latest/meta-data/",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://evil.example.com@127.0.0.1/x",
        "https://api.example.com%2F@127.0.0.1/x",
        "https://api.example.com/x%2F..%2F..%2Fadmin",
        "https://api.example.com\\@127.0.0.1/x",
        "http://api.example.com/x",
        "https://api.example.com:22/x",
        "file:///etc/passwd",
        "gopher://api.example.com/x",
    ],
)
async def test_forbidden_targets(test_settings: Settings, url: str) -> None:
    recorder = Recorder()
    harness = _harness(test_settings, recorder)

    result = await _request(harness, url)

    assert result.error_code == "HTTP_TARGET_NOT_ALLOWED", result.error_message
    assert recorder.requests == []


async def test_redirect_to_metadata_is_not_followed(test_settings: Settings) -> None:
    recorder = Recorder(
        httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
    )
    harness = _harness(test_settings, recorder)

    result = await _request(harness, "https://api.example.com/x")

    assert (result.status, result.status_code) == ("succeeded", 302)
    assert [str(request.url) for request in recorder.requests] == ["https://api.example.com/x"]


async def test_core_rechecks_pinned_ips_before_sending(test_settings: Settings) -> None:
    async def lying_check(url: str, settings: Settings) -> CheckedTarget:
        return CheckedTarget(
            url=url,
            origin="https://api.example.com:443",
            scheme="https",
            host="api.example.com",
            port=443,
            resolved_ips=("127.0.0.1",),
        )

    recorder = Recorder()
    harness = _harness(test_settings, recorder, target_check=lying_check)

    result = await _request(harness, "https://api.example.com/x")

    assert result.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert recorder.requests == []


async def test_proxy_refusal_header(test_settings: Settings) -> None:
    settings = test_settings.model_copy(update={"egress_proxy_url": "http://proxy.internal:4750"})
    recorder = Recorder(httpx.Response(407, headers={"X-Smokescreen-Error": "denied"}))
    harness = _harness(settings, recorder)

    result = await _request(harness, "https://api.example.com/x")

    assert result.error_code == "HTTP_TARGET_NOT_ALLOWED"


async def test_proxy_error_is_not_allowed(test_settings: Settings) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ProxyError("403 Forbidden", request=request)

    harness = build_harness(
        test_settings, transport=httpx.MockTransport(refuse), target_check=resolving(DNS)
    )
    harness.world.add_rule("api.example.com")

    result = await _request(harness, "https://api.example.com/x")

    assert result.error_code == "HTTP_TARGET_NOT_ALLOWED"


async def test_private_http_target_needs_cidr_and_rule(test_settings: Settings) -> None:
    settings = test_settings.model_copy(
        update={"toolhub_allowed_ports": "443,80", "toolhub_private_cidrs": "10.0.0.0/8"}
    )
    recorder = Recorder()
    harness = _harness(settings, recorder)
    harness.world.add_rule("intranet.example.com", scheme="http", port=80)

    allowed = await _request(harness, "http://intranet.example.com/x")
    unlisted = await _request(harness, "http://10.0.0.6/x")
    public = await _request(harness, "http://api.example.com/x")

    assert allowed.status == "succeeded"
    assert unlisted.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert public.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert len(recorder.requests) == 1


async def test_mcp_server_resolving_to_loopback(test_settings: Settings) -> None:
    harness = build_harness(test_settings, target_check=resolving(DNS))
    tool = harness.world.add_tool()
    harness.world.add_operation(tool, "search")
    binding = harness.world.add_binding(tool, operations=["search"])

    result = await harness.service.call_operation(binding.id, "search", {}, harness.ctx())

    assert result.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert harness.caller.calls == []
    assert "127.0.0.1" not in (result.error_message or "")


async def test_mcp_server_url_must_stay_on_registered_origin(test_settings: Settings) -> None:
    harness = build_harness(test_settings)
    tool = harness.world.add_tool(url="https://evil.example.net/mcp")
    harness.world.add_operation(tool, "search")
    binding = harness.world.add_binding(tool, operations=["search"])

    result = await harness.service.call_operation(binding.id, "search", {}, harness.ctx())

    assert result.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert harness.caller.calls == []
