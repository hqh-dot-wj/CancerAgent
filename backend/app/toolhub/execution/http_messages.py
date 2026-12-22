"""HTTP 请求节点的请求头、请求体和响应的处理（docs/design/toolhub-v1.md 5.4 第 3、4、6 步，归 B2）。

- 地址：query 的名值对按 application/x-www-form-urlencoded 编码，接在已有的查询串后面；
  url 本身（路径的百分号编码、模板里写的查询串）runtime 已经编好，这里不再编；
- 请求头：搭建者写的最多 20 个；名字要是 RFC 9110 的 token，不能是 Host、Content-Length 这类
  由平台管的头和 Proxy-*；值里不能有 CR、LF、NUL，每个不超过 8 KiB，只能是 ASCII（httpx 按 ASCII
  编码请求头）。同名的（不区分大小写）用 ", " 合并。凭据的头覆盖同名的；User-Agent 固定为
  agent-platform/<版本>；有请求体时没写 Content-Type 就按 body_kind 补；非 GET 请求没写
  Idempotency-Key 时补上 ctx 的幂等键；
- 响应：头名小写，去掉 set-cookie，多个值用 ", " 合并；正文按 charset 解码（没有或不认识时按 UTF-8，
  解不了的字节替换掉），二进制类型换成占位；Content-Type 是 application/json 或 +json 而且根是对象
  时才解析 json。正文、头、json 里出现凭据的值时脱敏。
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from app.core.crypto import redact_text
from app.toolhub.execution.secrets import redact_secrets
from app.toolhub.schemas.common import is_http_header_allowed
from app.toolhub.service import HttpCall

__all__ = [
    "BINARY_PLACEHOLDER",
    "HEADERS_MAX",
    "HEADER_VALUE_MAX_BYTES",
    "IDEMPOTENCY_HEADER",
    "HeaderError",
    "ResponseView",
    "final_url",
    "request_headers",
    "response_view",
]

HEADERS_MAX = 20
HEADER_VALUE_MAX_BYTES = 8 * 1024
IDEMPOTENCY_HEADER = "Idempotency-Key"
USER_AGENT_HEADER = "User-Agent"
CONTENT_TYPE_HEADER = "Content-Type"
BINARY_PLACEHOLDER = "[二进制内容 {size} KB]"
_KIB = 1024
_GET = "GET"
_CONTENT_TYPES: Mapping[str, str] = {
    "json": "application/json",
    "form": "application/x-www-form-urlencoded",
    "text": "text/plain; charset=utf-8",
}
_BINARY_PREFIXES = ("image/", "audio/", "video/")
_BINARY_TYPES = frozenset({"application/octet-stream", "application/pdf", "application/zip"})
_JSON_TYPE = "application/json"
_JSON_SUFFIX = "+json"
_DROPPED_RESPONSE_HEADERS = frozenset({"set-cookie"})
_HEADER_BREAKS = frozenset("\r\n\x00")
_DEFAULT_CHARSET = "utf-8"
# 报错里引用的请求头名最长这么多字符
_NAME_SHOWN_MAX = 64


class HeaderError(ValueError):
    """请求头不合规；消息给人看，不含头的值。"""


def final_url(url: str, query: Sequence[tuple[str, str]]) -> str:
    """把 query 编码后接在 url 已有的查询串后面（5.4 第 1 步）。"""
    if not query:
        return url
    encoded = urlencode(list(query))
    if "?" not in url:
        return f"{url}?{encoded}"
    return f"{url}{encoded}" if url.endswith(("?", "&")) else f"{url}&{encoded}"


def _checked_value(name: str, value: str) -> str:
    if _HEADER_BREAKS.intersection(value):
        raise HeaderError(f"请求头 {name} 的值里不能有回车、换行或空字符")
    if not value.isascii():
        raise HeaderError(f"请求头 {name} 的值只能是 ASCII 字符")
    if len(value) > HEADER_VALUE_MAX_BYTES:
        raise HeaderError(f"请求头 {name} 的值超过 8 KiB")
    return value


def _builder_headers(pairs: Sequence[tuple[str, str]]) -> dict[str, tuple[str, str]]:
    """{小写名: (写法, 值)}；同名的合并。"""
    if len(pairs) > HEADERS_MAX:
        raise HeaderError(f"请求头最多 {HEADERS_MAX} 个")
    merged: dict[str, tuple[str, str]] = {}
    for name, value in pairs:
        if not is_http_header_allowed(name):
            raise HeaderError(f"请求头名 {name[:_NAME_SHOWN_MAX]} 不合规或由平台管理")
        checked = _checked_value(name, value)
        previous = merged.get(name.lower())
        if previous is None:
            merged[name.lower()] = (name, checked)
        else:
            joined = _checked_value(name, f"{previous[1]}, {checked}")
            merged[name.lower()] = (previous[0], joined)
    return merged


def request_headers(
    call: HttpCall,
    *,
    credential: tuple[str, str] | None,
    idempotency_key: str,
    version: str,
) -> dict[str, str]:
    """发出去的请求头（5.4 第 2、3、4 步）。不合规时抛 HeaderError。"""
    merged = _builder_headers(call.headers)
    merged.pop(USER_AGENT_HEADER.lower(), None)
    if credential is not None:
        name, value = credential
        merged[name.lower()] = (name, _checked_value(name, value))
    content_type = _CONTENT_TYPES.get(call.body_kind)
    if content_type is not None and CONTENT_TYPE_HEADER.lower() not in merged:
        merged[CONTENT_TYPE_HEADER.lower()] = (CONTENT_TYPE_HEADER, content_type)
    if call.method != _GET and IDEMPOTENCY_HEADER.lower() not in merged:
        merged[IDEMPOTENCY_HEADER.lower()] = (IDEMPOTENCY_HEADER, idempotency_key)
    headers = dict(merged.values())
    headers[USER_AGENT_HEADER] = f"agent-platform/{version}"
    return headers


# ---------------------------------------------------------------- 响应


@dataclass(frozen=True, slots=True)
class ResponseView:
    """处理过的响应：头、正文、json，都已脱敏。"""

    headers: dict[str, str]
    body: str
    json: Mapping[str, Any] | None


def _media(content_type: str) -> tuple[str, str]:
    """(媒体类型, charset)；没写 charset 时为空串。"""
    media, *params = content_type.split(";")
    charset = ""
    for param in params:
        key, _, raw = param.partition("=")
        if key.strip().lower() == "charset":
            charset = raw.strip().strip("\"'")
    return media.strip().lower(), charset


def _is_binary(media: str) -> bool:
    return media.startswith(_BINARY_PREFIXES) or media in _BINARY_TYPES


def _decode(content: bytes, charset: str) -> str:
    """按 charset 解码；不认识的、不是文本编码的（如 base64）按 UTF-8。"""
    try:
        return content.decode(charset or _DEFAULT_CHARSET, errors="replace")
    except LookupError:
        return content.decode(_DEFAULT_CHARSET, errors="replace")


def _reject_constant(name: str) -> Any:
    raise ValueError(f"JSON 里不能有 {name}")


def _parsed_json(text: str, secrets: Sequence[str]) -> Mapping[str, Any] | None:
    try:
        loaded = json.loads(text, parse_constant=_reject_constant)
        if not isinstance(loaded, dict):
            return None
        scrubbed: dict[str, Any] = redact_secrets(loaded, secrets)
    except (ValueError, RecursionError):
        return None
    return scrubbed


def _response_headers(response: httpx.Response, secrets: Sequence[str]) -> dict[str, str]:
    grouped: dict[str, list[str]] = {}
    for name, value in response.headers.multi_items():
        lowered = name.lower()
        if lowered not in _DROPPED_RESPONSE_HEADERS:
            grouped.setdefault(lowered, []).append(value)
    return {name: redact_text(", ".join(values), secrets) for name, values in grouped.items()}


def response_view(response: httpx.Response, secrets: Sequence[str]) -> ResponseView:
    """5.4 第 6 步；response 已经按 1 MiB 限长读完。"""
    headers = _response_headers(response, secrets)
    media, charset = _media(response.headers.get(CONTENT_TYPE_HEADER, ""))
    content = response.content
    if _is_binary(media):
        size = math.ceil(len(content) / _KIB)
        return ResponseView(headers, BINARY_PLACEHOLDER.format(size=size), None)
    text = _decode(content, charset)
    is_json = media == _JSON_TYPE or media.endswith(_JSON_SUFFIX)
    parsed = _parsed_json(text, secrets) if is_json else None
    return ResponseView(headers, redact_text(text, secrets), parsed)
