"""HTTP 请求节点的资源上限（docs/design/toolhub-v1.md 5.4、8.6）。

响应边读边计数，超过上限就停，不把整个响应读进内存；请求体按字节数卡上限；超时取节点的
timeout_ms 和运行剩余时间中较小的，挂住的服务也会按时结束；请求头的个数和长度有上限；
回车换行注入的请求头整条拒绝，不发请求。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.toolhub.execution.http_messages import HEADER_VALUE_MAX_BYTES, HEADERS_MAX
from app.toolhub.service import HttpCall, HttpCallResult
from tests.helpers.toolhub_execution_fakes import PUBLIC_IP, Harness, build_harness, resolving

pytestmark = pytest.mark.security

URL = "https://api.example.com/v1/x"
CHUNK = b"x" * 65_536


class _Endless(httpx.AsyncByteStream):
    """无限长的响应体，记下被读了多少块。"""

    def __init__(self) -> None:
        self.chunks = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            self.chunks += 1
            yield CHUNK


def _harness(settings: Settings, handler: Any) -> Harness:
    harness = build_harness(
        settings,
        transport=httpx.MockTransport(handler),
        target_check=resolving({"api.example.com": [PUBLIC_IP]}),
    )
    harness.world.add_rule("api.example.com")
    return harness


def _call(**changes: Any) -> HttpCall:
    values: dict[str, Any] = {
        "method": "POST",
        "url": URL,
        "query": (),
        "headers": (),
        "body": None,
        "body_kind": "none",
        "credential_id": None,
        "timeout_ms": 10_000,
    }
    return HttpCall(**(values | changes))


async def _request(harness: Harness, call: HttpCall, **ctx: Any) -> HttpCallResult:
    return await harness.service.http_request(call, harness.ctx(**ctx))


async def test_endless_response_stops_at_limit(test_settings: Settings) -> None:
    stream = _Endless()
    harness = _harness(test_settings, lambda _r: httpx.Response(200, stream=stream))

    result = await _request(harness, _call())

    assert result.error_code == "HTTP_FAILED"
    assert "响应超过 1 MiB" in (result.error_message or "")
    limit_chunks = test_settings.toolhub_http_max_response_bytes // len(CHUNK)
    assert stream.chunks <= limit_chunks + 2


async def test_request_body_limit_is_exact(test_settings: Settings) -> None:
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(len(request.content))
        return httpx.Response(200)

    settings = test_settings.model_copy(update={"toolhub_http_max_request_bytes": 10})
    harness = _harness(settings, handler)

    at_limit = await _request(harness, _call(body=b"0123456789", body_kind="text"))
    over = await _request(harness, _call(body=b"0123456789!", body_kind="text"))

    assert at_limit.status == "succeeded"
    assert over.error_code == "HTTP_FAILED"
    assert seen == [10]


async def test_hanging_server_times_out_by_node_timeout(test_settings: Settings) -> None:
    async def hang(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200)

    harness = _harness(test_settings, hang)
    started = time.monotonic()

    result = await _request(harness, _call(timeout_ms=200))

    assert (result.status, result.error_code) == ("timeout", "HTTP_FAILED")
    assert time.monotonic() - started < 5


async def test_timeout_is_capped_by_run_deadline(test_settings: Settings) -> None:
    async def hang(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200)

    harness = _harness(test_settings, hang)
    started = time.monotonic()

    result = await _request(harness, _call(timeout_ms=60_000), seconds=0.2)

    assert result.status == "timeout"
    assert time.monotonic() - started < 5


@pytest.mark.parametrize(
    "headers",
    [
        (("X-A", "a\r\nHost: evil.example.com"),),
        (("X-A", "a\r\n\r\nGET /admin HTTP/1.1"),),
        (("X-A", "a\x00b"),),
        (("X-A\r\nX-B", "a"),),
    ],
)
async def test_header_injection_is_refused(
    test_settings: Settings, headers: tuple[tuple[str, str], ...]
) -> None:
    sent: list[httpx.Request] = []
    harness = _harness(test_settings, lambda r: sent.append(r) or httpx.Response(200))

    result = await _request(harness, _call(headers=headers))

    assert result.error_code == "HTTP_FAILED"
    assert sent == []
    assert "evil" not in (result.error_message or "")


async def test_header_count_and_size_limits(test_settings: Settings) -> None:
    harness = _harness(test_settings, lambda _r: httpx.Response(200))
    at_count = tuple((f"X-{i}", "v") for i in range(HEADERS_MAX))
    at_size = (("X-A", "a" * HEADER_VALUE_MAX_BYTES),)
    merged_over = (("X-A", "a" * (HEADER_VALUE_MAX_BYTES // 2)),) * 2 + (("X-A", "a"),)

    assert (await _request(harness, _call(headers=at_count))).status == "succeeded"
    assert (await _request(harness, _call(headers=at_size))).status == "succeeded"
    over = await _request(harness, _call(headers=merged_over))
    assert over.error_code == "HTTP_FAILED"
