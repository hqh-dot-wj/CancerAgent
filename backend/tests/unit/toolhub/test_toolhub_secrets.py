"""凭据的加密、请求头、脱敏提示和地址的源（toolhub-v1.md 2.6、3.2、第 6 节、5.2）。"""

from __future__ import annotations

import pytest

from app.core.crypto import CryptoError, EnvelopeCipher
from app.toolhub.execution.egress import origin_of
from app.toolhub.execution.secrets import (
    SecretColumn,
    basic_secret,
    credential_fingerprint,
    decrypt_secret,
    encrypt_secret,
    header_values_secret,
    http_credential_header,
    http_credential_hint,
    http_credential_secrets,
    mask_secret,
    mcp_auth_headers,
    mcp_secret_hint,
    mcp_secrets,
    url_hint,
    url_secrets,
)

pytestmark = pytest.mark.unit

CIPHER = EnvelopeCipher(active_version=1, key_ring={1: "unit-test-master-key-0123456789abcdef"})


def test_ciphertext_is_bound_to_the_row() -> None:
    column = SecretColumn.TOOL_CREDENTIAL
    token = encrypt_secret(CIPHER, column, "tool_a", "sk-secret-value")
    assert decrypt_secret(CIPHER, column, "tool_a", token) == "sk-secret-value"
    with pytest.raises(CryptoError):
        decrypt_secret(CIPHER, SecretColumn.TOOL_CREDENTIAL, "tool_b", token)
    with pytest.raises(CryptoError):
        decrypt_secret(CIPHER, SecretColumn.BINDING_CREDENTIAL, "tool_a", token)


@pytest.mark.parametrize(
    ("value", "masked"),
    [("abc", "***"), ("abcdefgh", "ab***"), ("sk-abcdefghxyz", "sk-ab...xyz")],
)
def test_mask_secret(value: str, masked: str) -> None:
    assert mask_secret(value) == masked


def test_bearer_headers_hint_and_secrets() -> None:
    assert mcp_auth_headers("bearer", (), "sk-abcdefghxyz") == (
        ("Authorization", "Bearer sk-abcdefghxyz"),
    )
    assert mcp_secret_hint("bearer", (), "sk-abcdefghxyz") == "Bearer sk-ab...xyz"
    assert mcp_secrets("bearer", (), "sk-abcdefghxyz") == ("sk-abcdefghxyz",)


def test_header_values_follow_the_tool_header_names() -> None:
    secret = header_values_secret({"X-Team": "team-0001", "X-Api-Key": "key-abcdefgh"})
    names = ("X-Api-Key", "X-Team")
    assert mcp_auth_headers("headers", names, secret) == (
        ("X-Api-Key", "key-abcdefgh"),
        ("X-Team", "team-0001"),
    )
    assert (
        mcp_secret_hint("headers", names, secret) == "X-Api-Key: key-a...fgh, X-Team: team-...001"
    )
    assert mcp_secrets("headers", names, secret) == ("key-abcdefgh", "team-0001")


def test_no_auth_has_no_headers() -> None:
    assert mcp_auth_headers("none", (), None) == ()
    assert mcp_secret_hint("none", (), None) is None
    assert mcp_secrets("bearer", (), None) == ()


def test_fingerprint_changes_with_the_binding_or_the_secret() -> None:
    base = credential_fingerprint("sk-1", "bind_a")
    assert base == credential_fingerprint("sk-1", "bind_a")
    assert base != credential_fingerprint("sk-1", "bind_b")
    assert base != credential_fingerprint("sk-2", "bind_a")
    assert len(base) == len(credential_fingerprint(None, None))


def test_http_credentials() -> None:
    basic = basic_secret("alice", "password-123")
    name, value = http_credential_header("basic", None, basic)
    assert (name, value) == ("Authorization", "Basic YWxpY2U6cGFzc3dvcmQtMTIz")
    # 编码后的令牌也要脱敏：服务回显 Authorization 时遮得住
    assert http_credential_secrets("basic", basic) == ("password-123", "YWxpY2U6cGFzc3dvcmQtMTIz")
    assert http_credential_hint("basic", None, basic) == "Basic al***:passw...123"
    assert http_credential_header("header", "X-Api-Key", "k-1") == ("X-Api-Key", "k-1")
    assert http_credential_hint("bearer", None, "tok-abcdefgh") == "Bearer tok-a...fgh"
    with pytest.raises(ValueError, match="请求头名"):
        http_credential_header("header", None, "k-1")


def test_url_hint_and_secrets() -> None:
    url = "https://mcp.example.com/v1/abcdefghijklmnopqrstu/mcp?key=sk-query-secret&x=1#frag"
    assert url_hint(url) == "https://mcp.example.com/v1/…/mcp"
    assert url_secrets(url) == ("abcdefghijklmnopqrstu", "sk-query-secret", "1")


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("https://Example.COM/mcp", "https://example.com:443"),
        ("http://10.0.0.5:8080/x", "http://10.0.0.5:8080"),
        ("https://例子.测试/a", "https://xn--fsqu00a.xn--0zwm56d:443"),
        ("https://[::1]:8443/", "https://[::1]:8443"),
    ],
)
def test_origin_of(url: str, origin: str) -> None:
    assert origin_of(url) == origin


@pytest.mark.parametrize("url", ["example.com/mcp", "https:///path", "ftp://h/x"])
def test_origin_of_rejects_incomplete_addresses(url: str) -> None:
    with pytest.raises(ValueError, match="协议|主机"):
        origin_of(url)
