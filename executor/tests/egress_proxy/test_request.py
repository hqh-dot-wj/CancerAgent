"""沙箱侧的请求头：解析、Proxy-Authorization、目标的 host:port、错误响应（6.2）。纯函数。"""

from __future__ import annotations

import base64
import hashlib
from http import HTTPStatus

import pytest

from app.egress_proxy.request import (
    HEAD_MAX_BYTES,
    Rejected,
    error_response,
    parse_authority,
    parse_head,
    proxy_token,
    token_digest,
)

TOKEN = "sandbox-test-token-0123456789abcdefghijklm"


def basic(credentials: str) -> str:
    return "Basic " + base64.b64encode(credentials.encode()).decode()


def head(*lines: str) -> bytes:
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def test_parse_connect_head() -> None:
    request = parse_head(
        head(
            "CONNECT api.example.test:443 HTTP/1.1",
            "Host: api.example.test:443",
            f"Proxy-Authorization: {basic(f'exec:{TOKEN}')}",
            "User-Agent: probe/1.0",
        )
    )
    assert request.method == "CONNECT"
    assert request.target == "api.example.test:443"
    assert proxy_token(request.authorization) == TOKEN
    assert TOKEN not in repr(request)


def test_field_names_are_case_insensitive_and_http10_is_accepted() -> None:
    request = parse_head(
        head("CONNECT api.example.test:443 HTTP/1.0", f"proxy-authorization:{basic('exec:x')}")
    )
    assert proxy_token(request.authorization) == "x"


def test_no_or_repeated_authorization_is_none() -> None:
    assert parse_head(head("CONNECT a.example.test:443 HTTP/1.1")).authorization is None
    twice = parse_head(
        head(
            "CONNECT a.example.test:443 HTTP/1.1",
            f"Proxy-Authorization: {basic('exec:one')}",
            f"Proxy-Authorization: {basic('exec:two')}",
        )
    )
    assert twice.authorization is None


@pytest.mark.parametrize(
    "raw",
    [
        head("CONNECT 例子.example.test:443 HTTP/1.1"),
        head("CONNECT a.example.test:443 HTTP/1.1", "X-Name: café"),
        head("CONNECT a.example.test:443"),
        head("CONNECT a.example.test:443 HTTP/2"),
        head("CONNECT  a.example.test:443 HTTP/1.1"),
        head("CONNECT a.example.test:443 HTTP/1.1 extra"),
        head("CONN(ECT a.example.test:443 HTTP/1.1"),
        head("CONNECT a.example.test:443 HTTP/1.1", "no colon here"),
        head("CONNECT a.example.test:443 HTTP/1.1", "Bad Name: x"),
        head("CONNECT a.example.test:443 HTTP/1.1", "X-A: 1", " folded"),
        head("CONNECT a.example.test:443 HTTP/1.1", "X-A: \x01"),
        b"CONNECT a.example.test:443 HTTP/1.1\r\n",
        head("CONNECT a.example.test:443 HTTP/1.1", "X-Pad: " + "a" * HEAD_MAX_BYTES),
    ],
)
def test_malformed_heads_are_400(raw: bytes) -> None:
    with pytest.raises(Rejected) as caught:
        parse_head(raw)
    assert caught.value.status == HTTPStatus.BAD_REQUEST
    assert caught.value.result == "bad_request"


def test_head_limit_counts_the_blank_line() -> None:
    first = "CONNECT a.example.test:443 HTTP/1.1"
    prefix = f"{first}\r\nX-Pad: "
    pad = HEAD_MAX_BYTES - len(prefix) - len("\r\n\r\n")
    exact = head(first, "X-Pad: " + "a" * pad)
    assert len(exact) == HEAD_MAX_BYTES
    assert parse_head(exact).method == "CONNECT"
    with pytest.raises(Rejected):
        parse_head(head(first, "X-Pad: " + "a" * (pad + 1)))


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "",
        "Bearer " + TOKEN,
        basic(f"root:{TOKEN}"),
        basic(f"EXEC:{TOKEN}"),
        basic("exec:"),
        basic(f"exec{TOKEN}"),
        "Basic not*base64",
        "Basic " + base64.b64encode(b"exec:\xff\xfe").decode(),
        "Basic",
    ],
)
def test_bad_credentials_give_no_token(authorization: str | None) -> None:
    assert proxy_token(authorization) is None


def test_basic_scheme_is_case_insensitive() -> None:
    assert proxy_token(basic(f"exec:{TOKEN}").replace("Basic", "bAsIc")) == TOKEN


def test_token_digest_matches_the_executor_side() -> None:
    assert token_digest(TOKEN) == hashlib.sha256(TOKEN.encode("ascii")).hexdigest()


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("api.example.test:443", ("api.example.test", 443)),
        ("api.example.test:80", ("api.example.test", 80)),
        ("[2001:db8::1]:443", ("[2001:db8::1]", 443)),
        ("2001:db8::1:443", ("2001:db8::1", 443)),
    ],
)
def test_parse_authority(target: str, expected: tuple[str, int]) -> None:
    assert parse_authority(target) == expected


@pytest.mark.parametrize(
    "target",
    ["api.example.test", "api.example.test:", ":443", "api.example.test:https", "a.test:443443"],
)
def test_bad_authority_is_400(target: str) -> None:
    with pytest.raises(Rejected) as caught:
        parse_authority(target)
    assert caught.value.status == HTTPStatus.BAD_REQUEST


def test_error_response_is_a_status_line_and_one_sentence() -> None:
    response = error_response(HTTPStatus.FORBIDDEN, "域名不在本次执行的授权里")
    head_part, body = response.split(b"\r\n\r\n", 1)
    lines = head_part.decode("ascii").split("\r\n")
    assert lines[0] == "HTTP/1.1 403 Forbidden"
    assert "Content-Length: " + str(len(body)) in lines
    assert body.decode() == "域名不在本次执行的授权里\n"
    assert not any(line.startswith("Proxy-Authenticate") for line in lines)


def test_407_asks_for_basic_credentials() -> None:
    response = error_response(HTTPStatus.PROXY_AUTHENTICATION_REQUIRED, "代理认证失败")
    assert response.startswith(b"HTTP/1.1 407 Proxy Authentication Required\r\n")
    assert b'\r\nProxy-Authenticate: Basic realm="sandbox"\r\n' in response
