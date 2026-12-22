"""HTTP 请求节点：http_request（5.4、8.6）和发布时的 check_http_target（8.5）。

请求经 httpx.MockTransport 发出，DNS 换成查表（真实的 5.2 规则）。覆盖：query 编码、规范化后的
路径、白名单匹配（段边界、通配、点段）、凭据（归属、源、注入、回显脱敏）、请求头规则、请求体和
响应的大小上限、超时、不跟随重定向、非 2xx 也算成功、二进制占位，以及发布时的各个问题码。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.core.crypto import REDACTED
from app.toolhub.execution.http_messages import HEADERS_MAX
from app.toolhub.service import HttpCall, HttpCallResult
from tests.helpers.toolhub_execution_fakes import (
    AGENT_B,
    HTTP_TOKEN,
    PUBLIC_IP,
    Harness,
    build_harness,
    resolving,
)

pytestmark = pytest.mark.unit

API = "https://api.example.com"
P = "{{#start.query#}}"
LONG_SEGMENT = 300  # 超过规则列宽 255
DNS = {"api.example.com": [PUBLIC_IP], "a.b.example.com": [PUBLIC_IP], "example.com": [PUBLIC_IP]}

type Handler = Callable[[httpx.Request], httpx.Response]


class Recorder:
    """记下发出去的请求，按 handler 给出响应。"""

    def __init__(self, handler: Handler | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler or (lambda _request: httpx.Response(200, json={"ok": True}))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)


def _harness(settings: Settings, recorder: Recorder, **kwargs: Any) -> Harness:
    harness = build_harness(
        settings,
        transport=httpx.MockTransport(recorder),
        target_check=resolving(DNS),
        **kwargs,
    )
    harness.world.add_rule("api.example.com", path_prefix="/v1")
    return harness


def _call(url: str = f"{API}/v1/users", **changes: Any) -> HttpCall:
    values: dict[str, Any] = {
        "method": "GET",
        "url": url,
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


# ---------------------------------------------------------------- 成功


async def test_get_with_query_and_headers(test_settings: Settings) -> None:
    recorder = Recorder(
        lambda _r: httpx.Response(
            200,
            json={"items": [1]},
            headers=[("Set-Cookie", "sid=1"), ("X-Id", "a"), ("X-Id", "b")],
        )
    )
    harness = _harness(test_settings, recorder)
    call = _call(
        f"{API}/v1/users?page=1",
        query=(("q", "a b"), ("q", "中")),
        headers=(("X-Trace", "t1"), ("User-Agent", "spoof")),
    )

    result = await _request(harness, call)

    assert result.status == "succeeded"
    assert result.status_code == 200
    assert result.json == {"items": [1]}
    assert "set-cookie" not in result.headers
    assert result.headers["x-id"] == "a, b"
    (sent,) = recorder.requests
    assert str(sent.url) == f"{API}/v1/users?page=1&q=a+b&q=%E4%B8%AD"
    assert sent.headers["x-trace"] == "t1"
    assert sent.headers["user-agent"] == f"agent-platform/{test_settings.app_version}"
    assert "idempotency-key" not in sent.headers


async def test_post_adds_idempotency_key_and_content_type(test_settings: Settings) -> None:
    recorder = Recorder()
    harness = _harness(test_settings, recorder)
    call = _call(method="POST", body=b'{"a":1}', body_kind="json")

    result = await _request(harness, call, key="idem-abc")

    assert result.status == "succeeded"
    (sent,) = recorder.requests
    assert sent.headers["idempotency-key"] == "idem-abc"
    assert sent.headers["content-type"] == "application/json"
    assert sent.content == b'{"a":1}'


async def test_builder_content_type_wins(test_settings: Settings) -> None:
    recorder = Recorder()
    harness = _harness(test_settings, recorder)
    call = _call(
        method="PUT",
        body=b"x",
        body_kind="text",
        headers=(("Content-Type", "text/csv"), ("Idempotency-Key", "mine")),
    )

    await _request(harness, call)

    (sent,) = recorder.requests
    assert sent.headers["content-type"] == "text/csv"
    assert sent.headers["idempotency-key"] == "mine"


async def test_non_2xx_and_redirect_are_returned_as_is(test_settings: Settings) -> None:
    responses = iter(
        [
            httpx.Response(404, text="missing"),
            httpx.Response(302, headers={"Location": "http://169.254.169.254/"}),
        ]
    )
    recorder = Recorder(lambda _r: next(responses))
    harness = _harness(test_settings, recorder)

    missing = await _request(harness, _call())
    moved = await _request(harness, _call())

    assert (missing.status, missing.status_code, missing.body) == ("succeeded", 404, "missing")
    assert (moved.status, moved.status_code) == ("succeeded", 302)
    assert moved.headers["location"] == "http://169.254.169.254/"
    assert len(recorder.requests) == 2


async def test_binary_body_becomes_placeholder(test_settings: Settings) -> None:
    recorder = Recorder(
        lambda _r: httpx.Response(
            200, content=b"\x89PNG" * 600, headers={"Content-Type": "image/png"}
        )
    )
    harness = _harness(test_settings, recorder)

    result = await _request(harness, _call())

    assert result.body == "[二进制内容 3 KB]"
    assert result.json is None


async def test_dot_segments_are_resolved_before_matching_and_sending(
    test_settings: Settings,
) -> None:
    recorder = Recorder()
    harness = _harness(test_settings, recorder)

    inside = await _request(harness, _call(f"{API}/v1/./x/../users"))
    outside = await _request(harness, _call(f"{API}/v1/../admin"))

    assert inside.status == "succeeded"
    assert str(recorder.requests[0].url) == f"{API}/v1/users"
    assert outside.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert len(recorder.requests) == 1


# ---------------------------------------------------------------- 白名单


@pytest.mark.parametrize(
    "url",
    [
        f"{API}/v2/users",
        f"{API}/v10",
        f"{API}/v1%2Fadmin",
        "https://other.example.com/v1/users",
        f"{API}:8443/v1/users",
        "https://user:pw@api.example.com/v1/users",
        f"{API}/v1/users#frag",
    ],
)
async def test_outside_whitelist_is_refused(test_settings: Settings, url: str) -> None:
    recorder = Recorder()
    harness = _harness(test_settings, recorder)

    result = await _request(harness, _call(url))

    assert (result.status, result.error_code) == ("failed", "HTTP_TARGET_NOT_ALLOWED")
    assert recorder.requests == []


async def test_wildcard_rule_matches_one_level(test_settings: Settings) -> None:
    recorder = Recorder()
    harness = _harness(test_settings, recorder)
    harness.world.rules.clear()
    harness.world.add_rule("*.example.com")

    one = await _request(harness, _call(f"{API}/x"))
    two = await _request(harness, _call("https://a.b.example.com/x"))
    apex = await _request(harness, _call("https://example.com/x"))

    assert one.status == "succeeded"
    assert two.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert apex.error_code == "HTTP_TARGET_NOT_ALLOWED"


async def test_percent_encoding_is_normalised_like_rules(test_settings: Settings) -> None:
    recorder = Recorder()
    harness = _harness(test_settings, recorder)
    harness.world.rules.clear()
    harness.world.add_rule("api.example.com", path_prefix="/v1/a~b")

    result = await _request(harness, _call(f"{API}/v1/a%7eb/c%2a"))

    assert result.status == "succeeded"
    assert recorder.requests[0].url.raw_path == b"/v1/a~b/c%2A"


# ---------------------------------------------------------------- 凭据


async def test_credential_is_injected_and_echo_redacted(test_settings: Settings) -> None:
    recorder = Recorder(
        lambda request: httpx.Response(
            200,
            json={"auth": request.headers["authorization"]},
            headers={"X-Echo": request.headers["authorization"]},
        )
    )
    harness = _harness(test_settings, recorder)
    credential = harness.world.add_credential()
    call = _call(credential_id=credential.id, headers=(("Authorization", "Bearer mine"),))

    result = await _request(harness, call)

    (sent,) = recorder.requests
    assert sent.headers["authorization"] == f"Bearer {HTTP_TOKEN}"
    assert HTTP_TOKEN not in result.body
    assert HTTP_TOKEN not in result.headers["x-echo"]
    assert result.json == {"auth": f"Bearer {REDACTED}"}


async def test_credential_of_other_agent_or_missing(test_settings: Settings) -> None:
    recorder = Recorder()
    harness = _harness(test_settings, recorder)
    theirs = harness.world.add_credential(agent_id=AGENT_B)

    other = await _request(harness, _call(credential_id=theirs.id))
    missing = await _request(harness, _call(credential_id="hcr_missing"))

    assert other.error_code == "REPUBLISH_REQUIRED"
    assert missing.error_code == "REPUBLISH_REQUIRED"
    assert recorder.requests == []


async def test_credential_origin_must_match(test_settings: Settings) -> None:
    recorder = Recorder()
    harness = _harness(test_settings, recorder)
    credential = harness.world.add_credential(allowed_origin="https://other.example.com:443")

    result = await _request(harness, _call(credential_id=credential.id))

    assert result.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert recorder.requests == []


# ---------------------------------------------------------------- 请求头、大小、超时


@pytest.mark.parametrize(
    "headers",
    [
        (("X-A", "v\r\nX-Injected: 1"),),
        (("X-A", "v\nb"),),
        (("X-A", "中文"),),
        (("Host", "evil.example.com"),),
        (("Proxy-Authorization", "x"),),
        (("Bad Name", "x"),),
        tuple((f"X-{i}", "v") for i in range(HEADERS_MAX + 1)),
        (("X-A", "a" * (8 * 1024 + 1)),),
    ],
)
async def test_bad_headers_fail(
    test_settings: Settings, headers: tuple[tuple[str, str], ...]
) -> None:
    recorder = Recorder()
    harness = _harness(test_settings, recorder)

    result = await _request(harness, _call(headers=headers))

    assert (result.status, result.error_code) == ("failed", "HTTP_FAILED")
    assert recorder.requests == []


async def test_request_body_limit(test_settings: Settings) -> None:
    recorder = Recorder()
    settings = test_settings.model_copy(update={"toolhub_http_max_request_bytes": 4})
    harness = _harness(settings, recorder)

    result = await _request(harness, _call(method="POST", body=b"12345", body_kind="text"))

    assert result.error_code == "HTTP_FAILED"
    assert "请求体超过" in (result.error_message or "")
    assert recorder.requests == []


async def test_response_body_limit(test_settings: Settings) -> None:
    recorder = Recorder(lambda _r: httpx.Response(200, content=b"x" * 64))
    settings = test_settings.model_copy(update={"toolhub_http_max_response_bytes": 16})
    harness = _harness(settings, recorder)

    result = await _request(harness, _call())

    assert result.error_code == "HTTP_FAILED"
    assert "响应超过" in (result.error_message or "")


async def test_deadline_passed_is_timeout(test_settings: Settings) -> None:
    recorder = Recorder()
    harness = _harness(test_settings, recorder)

    result = await _request(harness, _call(), seconds=0)

    assert (result.status, result.error_code) == ("timeout", "HTTP_FAILED")
    assert recorder.requests == []


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (httpx.ConnectError("refused"), "failed"),
        (httpx.ReadTimeout("slow"), "timeout"),
    ],
)
async def test_transport_errors(test_settings: Settings, error: Exception, status: str) -> None:
    def explode(_request: httpx.Request) -> httpx.Response:
        raise error

    harness = _harness(test_settings, Recorder(explode))

    result = await _request(harness, _call())

    assert (result.status, result.error_code) == (status, "HTTP_FAILED")
    assert "api.example.com" not in (result.error_message or "")


async def test_unsupported_method(test_settings: Settings) -> None:
    harness = _harness(test_settings, Recorder())

    result = await _request(harness, _call(method="TRACE"))

    assert result.error_code == "HTTP_FAILED"


# ---------------------------------------------------------------- 发布时（8.5）


async def _check(harness: Harness, url: str, **kwargs: Any) -> str | None:
    return await harness.service.check_http_target(url, **kwargs)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        # 占位符之前写死的部分：后面接什么都要还在 /v1 里
        (f"{API}/v1/{P}", None),
        (f"{API}/v1/users/{P}", None),
        (f"{API}/v1?id={P}", None),
        (f"{API}/v1/users?id={P}", None),
        (f"{API}/v1{P}", "HTTP_TARGET_NOT_ALLOWED"),
        (f"{API}/v{P}", "HTTP_TARGET_NOT_ALLOWED"),
        (f"{API}/v2/{P}", "HTTP_TARGET_NOT_ALLOWED"),
        # 没有占位符：路径是完整的，照常匹配
        (f"{API}/v1", None),
        (f"{API}/v1/users", None),
        (f"{API}/v1?id=1", None),
        (f"{API}/v10", "HTTP_TARGET_NOT_ALLOWED"),
        (f"{API}/v", "HTTP_TARGET_NOT_ALLOWED"),
        ("https://other.example.com/v1/", "HTTP_TARGET_NOT_ALLOWED"),
        ("https://127.0.0.1/v1/", "HTTP_TARGET_NOT_ALLOWED"),
        ("https://localhost/v1/", "HTTP_TARGET_NOT_ALLOWED"),
        ("ftp://api.example.com/v1/", "HTTP_TARGET_NOT_ALLOWED"),
        (f"{API}:8443/v1/", "HTTP_TARGET_NOT_ALLOWED"),
    ],
)
async def test_check_http_target_templates(
    test_settings: Settings, url: str, expected: str | None
) -> None:
    harness = _harness(test_settings, Recorder())

    assert await _check(harness, url) == expected


async def test_long_paths_are_not_held_to_the_rule_column(test_settings: Settings) -> None:
    """规则的路径前缀最长 255 个字符；请求的路径不受这个限制。"""
    recorder = Recorder()
    harness = _harness(test_settings, recorder)
    path = "/v1/" + "a" * LONG_SEGMENT

    result = await _request(harness, _call(f"{API}{path}"))

    assert result.status == "succeeded"
    assert recorder.requests[0].url.raw_path == path.encode()
    assert await _check(harness, f"{API}{path}") is None
    assert await _check(harness, f"{API}{path}/{P}") is None


async def test_check_http_target_credential_codes(test_settings: Settings) -> None:
    harness = _harness(test_settings, Recorder())
    mine = harness.world.add_credential()
    other_origin = harness.world.add_credential(allowed_origin="https://x.example.com:443")
    theirs = harness.world.add_credential(agent_id=AGENT_B)
    agent = harness.ctx().agent_id
    prefix = f"{API}/v1/"

    assert await _check(harness, prefix, agent_id=agent, credential_id=mine.id) is None
    assert (
        await _check(harness, prefix, agent_id=agent, credential_id=other_origin.id)
        == "CREDENTIAL_ORIGIN_MISMATCH"
    )
    assert (
        await _check(harness, prefix, agent_id=agent, credential_id=theirs.id)
        == "CREDENTIAL_NOT_FOUND"
    )
    assert (
        await _check(harness, prefix, agent_id=agent, credential_id="hcr_missing")
        == "CREDENTIAL_NOT_FOUND"
    )


async def test_check_http_target_private_http(test_settings: Settings) -> None:
    settings = test_settings.model_copy(
        update={"toolhub_allowed_ports": "443,80", "toolhub_private_cidrs": "10.0.0.0/8"}
    )
    harness = _harness(settings, Recorder())
    harness.world.add_rule("10.1.2.3", scheme="http", port=80)

    assert await _check(harness, "http://10.1.2.3/x/") is None
    assert await _check(harness, "http://10.1.2.4/x/") == "HTTP_TARGET_NOT_ALLOWED"
    no_cidr = _harness(
        test_settings.model_copy(update={"toolhub_allowed_ports": "443,80"}), Recorder()
    )
    no_cidr.world.add_rule("10.1.2.3", scheme="http", port=80)
    assert await _check(no_cidr, "http://10.1.2.3/x/") == "HTTP_TARGET_NOT_ALLOWED"
