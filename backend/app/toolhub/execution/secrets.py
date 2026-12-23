"""凭据的加密、解密、请求头与脱敏（docs/design/toolhub-v1.md 2.6、3.2、第 6 节）。

B1、B2、B3 共用：注册、换连接时加密（B1），建绑定、HTTP 凭据时加密（B3），
同步、调用前解密（B1、B2）。
密文挪到别的行就解不开：AAD 带表名、列和行 id。明文只在调用前解密，不进日志、快照、事件和错误信息。

密文里存什么：
- MCP 工具级、绑定级凭据：auth_kind 为 bearer 时是令牌；为 headers 时是 {请求头名: 值} 的 JSON，
  键就是工具的 auth_header_names；
- HTTP 凭据：bearer 是令牌，header 是请求头的值，basic 是 {"username": …, "password": …} 的 JSON；
- 函数工具的工具级、绑定级密钥配置（executor-v1.md 10.4）：{配置项名: 值} 的 JSON，AAD 同 MCP 的
  凭据（TOOL_CREDENTIAL、BINDING_CREDENTIAL 加行 id）；提示每项一个，存在 secret_hints。
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from app.core.crypto import EnvelopeCipher, redact_text

__all__ = [
    "HINT_MAX_LENGTH",
    "URL_SECRET_SEGMENT_LENGTH",
    "SecretColumn",
    "basic_secret",
    "credential_fingerprint",
    "decrypt_secret",
    "encrypt_secret",
    "function_secret_hints",
    "function_secret_values",
    "function_secrets_plaintext",
    "header_values_secret",
    "http_credential_header",
    "http_credential_hint",
    "http_credential_secrets",
    "mask_secret",
    "mcp_auth_headers",
    "mcp_secret_hint",
    "mcp_secrets",
    "redact_secrets",
    "secret_aad",
    "url_hint",
    "url_secrets",
]

HINT_MAX_LENGTH = 128
# 地址里长于这个长度的路径段按密钥处理：有的托管服务把密钥放在路径里
URL_SECRET_SEGMENT_LENGTH = 16
_MASK_KEEP_HEAD = 5
_MASK_KEEP_TAIL = 3
_SHORT_SECRET = 8
_TINY_SECRET = 3
_ELLIPSIS = "…"


class SecretColumn(StrEnum):
    """加密列；值是 AAD 的前缀（2.6）。"""

    TOOL_URL = "installed_tool_url"
    TOOL_CREDENTIAL = "installed_tool_secret"
    BINDING_CREDENTIAL = "tool_binding_secret"
    HTTP_CREDENTIAL = "http_credential"


def secret_aad(column: SecretColumn, row_id: str) -> str:
    return f"{column.value}:{row_id}"


def encrypt_secret(
    cipher: EnvelopeCipher, column: SecretColumn, row_id: str, plaintext: str
) -> str:
    return cipher.encrypt(plaintext, aad=secret_aad(column, row_id))


def decrypt_secret(cipher: EnvelopeCipher, column: SecretColumn, row_id: str, token: str) -> str:
    """AAD 对不上（密文挪到了别的行）时抛 CryptoError。"""
    return cipher.decrypt(token, aad=secret_aad(column, row_id))


def mask_secret(value: str) -> str:
    """脱敏规则同 model_hub 的 mask_secret_prefix：前 5 位加后 3 位；不超过 8 位只露前 2 位。"""
    cleaned = value.strip()
    if len(cleaned) <= _TINY_SECRET:
        return "***"
    if len(cleaned) <= _SHORT_SECRET:
        return f"{cleaned[:2]}***"
    return f"{cleaned[:_MASK_KEEP_HEAD]}...{cleaned[-_MASK_KEEP_TAIL:]}"


def _hint(text: str) -> str:
    return text if len(text) <= HINT_MAX_LENGTH else text[: HINT_MAX_LENGTH - 1] + _ELLIPSIS


def _compact_json(value: Mapping[str, str]) -> str:
    return json.dumps(dict(value), ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _json_object(secret: str) -> dict[str, str]:
    loaded = json.loads(secret)
    if not isinstance(loaded, dict) or not all(isinstance(v, str) for v in loaded.values()):
        raise ValueError("凭据的明文不是 {名字: 字符串} 的 JSON 对象")
    return {str(key): value for key, value in loaded.items()}


# ---------------------------------------------------------------- MCP 工具、绑定的凭据


def header_values_secret(values: Mapping[str, str]) -> str:
    """auth_kind = headers 时要加密的明文。"""
    return _compact_json(values)


def mcp_auth_headers(
    auth_kind: str, header_names: Sequence[str], secret: str | None
) -> tuple[tuple[str, str], ...]:
    """组认证请求头（3.2）。auth_kind 取 none、bearer、headers；缺凭据时为空。"""
    if auth_kind == "none" or secret is None:
        return ()
    if auth_kind == "bearer":
        return (("Authorization", f"Bearer {secret}"),)
    values = _json_object(secret)
    return tuple((name, values[name]) for name in header_names)


def mcp_secret_hint(auth_kind: str, header_names: Sequence[str], secret: str | None) -> str | None:
    """secret_hint 列，如 Bearer sk-ab...xyz、X-Api-Key: ab***。"""
    headers = mcp_auth_headers(auth_kind, header_names, secret)
    if not headers:
        return None
    if auth_kind == "bearer":
        return _hint(f"Bearer {mask_secret(secret or '')}")
    return _hint(", ".join(f"{name}: {mask_secret(value)}" for name, value in headers))


def mcp_secrets(auth_kind: str, header_names: Sequence[str], secret: str | None) -> tuple[str, ...]:
    """这份凭据里要脱敏的明文：令牌、各请求头的值。"""
    if auth_kind == "none" or secret is None:
        return ()
    if auth_kind == "bearer":
        return (secret,)
    return tuple(value for _, value in mcp_auth_headers(auth_kind, header_names, secret))


def credential_fingerprint(secret: str | None, binding_id: str | None) -> str:
    """连接池的键之一（4.2）：解密后的凭据加绑定 id 的 SHA-256。"""
    seed = f"{binding_id or ''}\n{secret or ''}"
    return hashlib.sha256(seed.encode()).hexdigest()


# ---------------------------------------------------------------- HTTP 凭据


def basic_secret(username: str, password: str) -> str:
    """kind = basic 时要加密的明文。"""
    return _compact_json({"username": username, "password": password})


def _basic_token(secret: str) -> str:
    values = _json_object(secret)
    raw = f"{values['username']}:{values['password']}".encode()
    return base64.b64encode(raw).decode("ascii")


def http_credential_header(kind: str, header_name: str | None, secret: str) -> tuple[str, str]:
    """HTTP 凭据组成的请求头（5.4 第 2 步）。kind 取 bearer、basic、header。"""
    if kind == "bearer":
        return ("Authorization", f"Bearer {secret}")
    if kind == "basic":
        return ("Authorization", f"Basic {_basic_token(secret)}")
    if not header_name:
        raise ValueError("header 类的 HTTP 凭据缺请求头名")
    return (header_name, secret)


def http_credential_hint(kind: str, header_name: str | None, secret: str) -> str:
    if kind == "bearer":
        return _hint(f"Bearer {mask_secret(secret)}")
    if kind == "basic":
        values = _json_object(secret)
        return _hint(f"Basic {mask_secret(values['username'])}:{mask_secret(values['password'])}")
    return _hint(f"{header_name}: {mask_secret(secret)}")


def http_credential_secrets(kind: str, secret: str) -> tuple[str, ...]:
    """要脱敏的明文；basic 连同编码后的令牌一起，服务回显 Authorization 时也遮得住。"""
    if kind == "basic":
        values = _json_object(secret)
        return (values["password"], _basic_token(secret))
    return (secret,)


# ---------------------------------------------------------------- 地址


def url_hint(url: str) -> str:
    """server_url_hint 列：去掉查询串和片段，路径里长于 16 个字符的段换成 …。"""
    parts = urlsplit(url)
    segments = [
        _ELLIPSIS if len(segment) > URL_SECRET_SEGMENT_LENGTH else segment
        for segment in parts.path.split("/")
    ]
    return _hint(urlunsplit((parts.scheme, parts.netloc, "/".join(segments), "", "")))


def url_secrets(url: str) -> tuple[str, ...]:
    """地址里的密钥段：查询串的值、长于 16 个字符的路径段。"""
    parts = urlsplit(url)
    long_segments = [s for s in parts.path.split("/") if len(s) > URL_SECRET_SEGMENT_LENGTH]
    query_values = [value for _, value in parse_qsl(parts.query, keep_blank_values=False)]
    return tuple(dict.fromkeys([*long_segments, *query_values]))


# ---------------------------------------------------------------- 函数工具的密钥配置


def function_secrets_plaintext(values: Mapping[str, str]) -> str:
    """要加密的明文。全部密钥项都清空时不加密，secret_enc 存空。"""
    return _compact_json(values)


def function_secret_values(secret: str) -> dict[str, str]:
    """解密后的明文转回 {配置项名: 值}；不是这个形状时抛 ValueError。"""
    return _json_object(secret)


def function_secret_hints(values: Mapping[str, str]) -> dict[str, str]:
    return {name: _hint(mask_secret(value)) for name, value in values.items()}


# ---------------------------------------------------------------- 脱敏（B2 加）


def redact_secrets(value: Any, secrets: Sequence[str]) -> Any:
    """JSON 值里的字符串（对象的键和值、数组的项）出现密钥时换成 ***REDACTED***。

    只按密钥的值替换，不按键名整段遮掉（core 的 redact_value 会把 token、password 这类键的值
    全部遮掉，工具和 HTTP 接口正常返回的数据也会被误伤）。不到 6 个字符的密钥不替换（同 core）。
    嵌套太深时抛 RecursionError，由调用方决定丢掉这份数据。
    """
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, Mapping):
        return {redact_text(str(k), secrets): redact_secrets(v, secrets) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_secrets(item, secrets) for item in value]
    return value
