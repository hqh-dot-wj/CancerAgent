"""MCP 客户端的 httpx2 客户端（docs/design/toolhub-v1.md 4.1）：代理、超时、TLS、钉住 IP、计数。"""

from __future__ import annotations

import gzip
import ssl
from collections.abc import AsyncIterator

import certifi
import httpx2
import pytest

from app.core.config import Settings
from app.toolhub.execution.egress import CheckedTarget
from app.toolhub.mcp.transport import (
    CallProbe,
    GuardedTransport,
    PinnedTransport,
    ResponseTooLargeError,
    build_http_client,
    probing,
)

pytestmark = pytest.mark.unit

URL = "https://mcp.example.com/mcp"
TARGET = CheckedTarget(
    url=URL,
    origin="https://mcp.example.com:443",
    scheme="https",
    host="mcp.example.com",
    port=443,
    resolved_ips=("203.0.113.7", "203.0.113.8"),
)
LIMIT = 1024


class _Recorder:
    def __init__(self, *, refuse: set[str] | None = None, body: bytes = b"{}") -> None:
        self.requests: list[httpx2.Request] = []
        self._refuse = refuse or set()
        self._body = body

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if request.url.host in self._refuse:
            raise httpx2.ConnectError("refused", request=request)
        return httpx2.Response(200, content=self._body)


async def _send(transport: httpx2.AsyncBaseTransport, url: str = URL) -> httpx2.Response:
    async with httpx2.AsyncClient(transport=transport) as client:
        response = await client.post(url, content=b"{}")
        await response.aread()
        return response


# ---------------------------------------------------------------- 钉住 IP


async def test_pinned_transport_connects_to_the_checked_ip_with_original_host_and_sni() -> None:
    recorder = _Recorder()
    response = await _send(PinnedTransport(httpx2.MockTransport(recorder), TARGET))
    assert response.status_code == httpx2.codes.OK
    (sent,) = recorder.requests
    assert sent.url.host == "203.0.113.7"
    assert sent.url.path == "/mcp"
    assert sent.headers["host"] == "mcp.example.com"
    assert sent.extensions["sni_hostname"] == "mcp.example.com"


async def test_pinned_transport_tries_the_next_ip_when_one_refuses() -> None:
    recorder = _Recorder(refuse={"203.0.113.7"})
    response = await _send(PinnedTransport(httpx2.MockTransport(recorder), TARGET))
    assert response.status_code == httpx2.codes.OK
    assert [request.url.host for request in recorder.requests] == ["203.0.113.7", "203.0.113.8"]


async def test_pinned_transport_fails_when_all_ips_refuse() -> None:
    recorder = _Recorder(refuse={"203.0.113.7", "203.0.113.8"})
    with pytest.raises(httpx2.ConnectError):
        await _send(PinnedTransport(httpx2.MockTransport(recorder), TARGET))


@pytest.mark.parametrize(
    "url",
    [
        "https://other.example.com/mcp",
        "https://mcp.example.com:8443/mcp",
        "http://mcp.example.com/mcp",
        "https://203.0.113.7/mcp",
    ],
)
async def test_pinned_transport_refuses_other_origins(url: str) -> None:
    recorder = _Recorder()
    with pytest.raises(httpx2.ConnectError):
        await _send(PinnedTransport(httpx2.MockTransport(recorder), TARGET), url)
    assert recorder.requests == []


async def test_dns_rebinding_cannot_move_the_pinned_target() -> None:
    """解析结果在校验之后变成内网也没用：建连只用校验时的 IP，不再解析。"""
    recorder = _Recorder()
    transport = PinnedTransport(httpx2.MockTransport(recorder), TARGET)
    for _ in range(3):
        await _send(transport)
    assert {request.url.host for request in recorder.requests} == {"203.0.113.7"}


# ---------------------------------------------------------------- 计数、状态码、读超时


async def test_streamed_body_over_the_limit_is_interrupted() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(10):
            yield b"x" * 256

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=chunks())

    probe = CallProbe()
    guarded = GuardedTransport(httpx2.MockTransport(handler), max_response_bytes=LIMIT)
    with probing(probe), pytest.raises(ResponseTooLargeError):
        await _send(guarded)
    assert probe.too_large is True


async def test_declared_length_over_the_limit_fails_before_reading() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"y" * (LIMIT + 1))

    probe = CallProbe()
    guarded = GuardedTransport(httpx2.MockTransport(handler), max_response_bytes=LIMIT)
    with probing(probe), pytest.raises(ResponseTooLargeError):
        await _send(guarded)
    assert probe.too_large is True


async def test_compressed_body_is_counted_after_decompression() -> None:
    packed = gzip.compress(b"z" * (LIMIT * 4))
    assert len(packed) < LIMIT

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=packed, headers={"content-encoding": "gzip"})

    guarded = GuardedTransport(httpx2.MockTransport(handler), max_response_bytes=LIMIT)
    with pytest.raises(ResponseTooLargeError):
        await _send(guarded)


async def test_small_compressed_body_is_decoded_once() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, content=gzip.compress(b"hello"), headers={"content-encoding": "gzip"}
        )

    response = await _send(
        GuardedTransport(httpx2.MockTransport(handler), max_response_bytes=LIMIT)
    )
    assert response.content == b"hello"


async def test_probe_records_statuses_and_sets_the_read_timeout() -> None:
    seen: list[dict[str, float | None]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(dict(request.extensions["timeout"]))
        return httpx2.Response(401)

    probe = CallProbe(read_timeout=12.5)
    guarded = GuardedTransport(httpx2.MockTransport(handler), max_response_bytes=LIMIT)
    with probing(probe):
        await _send(guarded)
    assert probe.statuses == [401]
    assert probe.auth_failed()
    assert seen[0]["read"] == 12.5
    # 不在 probing 里的请求不受影响
    await _send(guarded)
    assert probe.statuses == [401]


# ---------------------------------------------------------------- 客户端的设置


def _inner(client: httpx2.AsyncClient) -> httpx2.AsyncBaseTransport:
    guarded = client._transport  # 只在测试里看装配结果
    assert isinstance(guarded, GuardedTransport)
    return guarded._inner


def test_dev_without_proxy_pins_ips_and_does_not_trust_env(test_settings: Settings) -> None:
    settings = test_settings.model_copy(update={"egress_proxy_url": None})
    client = build_http_client(
        settings, target=TARGET, headers=[("Authorization", "Bearer t")], read_timeout=30
    )
    assert isinstance(_inner(client), PinnedTransport)
    assert client.trust_env is False
    assert client.follow_redirects is False
    assert client.headers["authorization"] == "Bearer t"
    timeout = client.timeout
    assert (timeout.connect, timeout.write, timeout.pool, timeout.read) == (
        settings.toolhub_mcp_connect_timeout_seconds,
        settings.toolhub_mcp_write_timeout_seconds,
        settings.toolhub_mcp_pool_timeout_seconds,
        30,
    )


def test_proxy_is_used_when_configured(test_settings: Settings) -> None:
    settings = test_settings.model_copy(update={"egress_proxy_url": "http://smokescreen:4750"})
    client = build_http_client(settings, target=TARGET, headers=[], read_timeout=30)
    inner = _inner(client)
    assert isinstance(inner, httpx2.AsyncHTTPTransport)
    assert not isinstance(inner, PinnedTransport)
    pool = inner._pool  # 只在测试里看代理是否装上
    assert "Proxy" in type(pool).__name__


def test_private_ca_bundle_is_loaded(test_settings: Settings) -> None:
    from app.toolhub.mcp import transport

    settings = test_settings.model_copy(update={"toolhub_ca_bundle": certifi.where()})
    verify = transport._verify(settings)
    assert isinstance(verify, ssl.SSLContext)
    assert verify.verify_mode == ssl.CERT_REQUIRED
    assert verify.check_hostname is True
    assert transport._verify(test_settings.model_copy(update={"toolhub_ca_bundle": None})) is True
