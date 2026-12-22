"""HTTP 请求节点的取值校验（docs/design/agent-v1.md 第 3.3 节；toolhub-v1.md 5.2、5.4、8.5 节）。

结构校验第 7 步的一部分，不查库。地址在不在出网白名单、凭据和地址的源对不对，由资源校验经
toolhub 的 check_http_target 查（tool_resources.py）：传地址模板原样，写死的部分由 toolhub 截。

- 地址必填。协议、主机和端口要写死：第一个占位符之前要有完整的 scheme://host[:port]，
  后面紧跟 / 或 ?；协议只能是 http、https；不能带用户名和密码，不能带片段（toolhub 不收），
  写死的部分不能有空白。不满足的报一条 FIELD_INVALID（/config/url）。
- 请求头的名字必填，要符合 RFC 9110 的 token，不能是 Host、Content-Length 这类由 toolhub 管的头，
  也不能是 Proxy-*；值里写死的部分不能有 CR、LF、NUL。
- Authorization、Cookie、X-Api-Key 这类头的值写的是常量（不含占位符）时给 warning SECRET_IN_DSL。
- 查询参数、表单项的名字必填，不能有控制字符；选了凭据时 credential_id 必填。
- json 请求体必填，按运行时的规则（runtime/nodes/http_render.py）替换占位符后要能解析成 JSON：
  引号内的占位符换成空串，裸占位符换成 null；字符串里紧跟在反斜杠后面的占位符运行时会拒绝，
  这里同样不行。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.agent.dsl.nodes import HttpAuthCredential, HttpBody, HttpPair, HttpRequestConfig
from app.agent.dsl.template import PLACEHOLDER_RE, TextSegment, parse_template
from app.agent.enums import AgentKind
from app.agent.validation.common import Found, blank, require_text
from app.agent.validation.report import IssueCode

__all__ = [
    "BODY_PATH",
    "CREDENTIAL_PATH",
    "URL_PATH",
    "http_request_values",
    "json_template_ok",
    "static_prefix",
    "url_fixed",
]

URL_PATH = "/config/url"
BODY_PATH = "/config/body/content"
CREDENTIAL_PATH = "/config/auth/credential_id"
_SCHEMES = frozenset({"http", "https"})
_URL_HEAD = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*)://(?P<authority>[^/?#\s]*)")
_AUTHORITY_END = ("/", "?")
_FRAGMENT = "#"
_USERINFO = "@"
# RFC 9110 5.6.2 的 token
_TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
# toolhub 自己管的头（toolhub-v1.md 5.4），按小写比
_FORBIDDEN_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "upgrade",
        "te",
        "trailer",
    }
)
_PROXY_PREFIX = "proxy-"
# 值写成常量时提示改用凭据的头，按小写比
_SECRET_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "x-api-key",
        "api-key",
        "x-auth-token",
        "x-access-token",
    }
)
_HEADER_BREAKS = re.compile(r"[\r\n\x00]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE = re.compile(r"\s")
_IN_STRING_VALUE = ""
_BARE_VALUE = "null"


def http_request_values(config: HttpRequestConfig, kind: AgentKind, found: Found) -> None:
    if blank(config.url):
        found.report(IssueCode.FIELD_REQUIRED, URL_PATH)
    elif not url_fixed(config.url):
        found.report(IssueCode.FIELD_INVALID, URL_PATH)
    _pair_names(found, "/config/query", config.query)
    _header_issues(found, config.headers)
    _body_issues(found, config.body)
    if isinstance(config.auth, HttpAuthCredential):
        require_text(found, CREDENTIAL_PATH, config.auth.credential_id)


# ---------------------------------------------------------------- 地址


def static_prefix(url: str) -> str:
    """地址模板在第一个占位符之前写死的部分；没有占位符时是整个地址。"""
    match = PLACEHOLDER_RE.search(url)
    return url if match is None else url[: match.start()]


def url_fixed(url: str) -> bool:
    """协议、主机和端口写死，第一个占位符只在路径或查询串里；写死的部分没有空白和片段。"""
    for segment in parse_template(url):
        text = segment.text if isinstance(segment, TextSegment) else ""
        if _FRAGMENT in text or _WHITESPACE.search(text):
            return False
    prefix = static_prefix(url)
    head = _URL_HEAD.match(prefix)
    if head is None or head.group("scheme").lower() not in _SCHEMES:
        return False
    rest = prefix[head.end() :]
    templated = len(prefix) < len(url)
    if (rest or templated) and not rest.startswith(_AUTHORITY_END):
        return False
    return _authority_ok(head.group("authority"))


def _authority_ok(authority: str) -> bool:
    """主机不能为空，不带用户名和密码；写了端口要是 1–65535。"""
    if _USERINFO in authority:
        return False
    try:
        parts = urlsplit(f"//{authority}")
        port = parts.port
    except ValueError:
        return False
    return bool(parts.hostname) and (port is None or port >= 1)


# ---------------------------------------------------------------- 名值对


def _pair_names(found: Found, base: str, pairs: Sequence[HttpPair]) -> None:
    for index, pair in enumerate(pairs):
        path = f"{base}/{index}/name"
        if blank(pair.name):
            found.report(IssueCode.FIELD_REQUIRED, path)
        elif _CONTROL.search(pair.name):
            found.report(IssueCode.FIELD_INVALID, path)


def _header_name_ok(name: str) -> bool:
    lowered = name.lower()
    allowed = lowered not in _FORBIDDEN_HEADERS and not lowered.startswith(_PROXY_PREFIX)
    return allowed and _TOKEN.fullmatch(name) is not None


def _secret_constant(pair: HttpPair) -> bool:
    secret = pair.name.strip().lower() in _SECRET_HEADERS
    return secret and not blank(pair.value) and PLACEHOLDER_RE.search(pair.value) is None


def _header_issues(found: Found, headers: Sequence[HttpPair]) -> None:
    for index, pair in enumerate(headers):
        base = f"/config/headers/{index}"
        if blank(pair.name):
            found.report(IssueCode.FIELD_REQUIRED, f"{base}/name")
        elif not _header_name_ok(pair.name):
            found.report(IssueCode.FIELD_INVALID, f"{base}/name")
        written = PLACEHOLDER_RE.sub("", pair.value)
        if _HEADER_BREAKS.search(written):
            found.report(IssueCode.FIELD_INVALID, f"{base}/value")
        elif _secret_constant(pair):
            found.report(IssueCode.SECRET_IN_DSL, f"{base}/value")


# ---------------------------------------------------------------- 请求体


def _body_issues(found: Found, body: HttpBody) -> None:
    if body.kind == "json":
        if blank(body.content):
            found.report(IssueCode.FIELD_REQUIRED, BODY_PATH)
        elif not json_template_ok(body.content):
            found.report(IssueCode.FIELD_INVALID, BODY_PATH)
    elif body.kind == "form":
        _pair_names(found, "/config/body/form", body.form)


@dataclass(slots=True)
class _JsonScan:
    """只看搭建者写的文字段，记下此刻在不在 JSON 字符串里：替换进去的值不改变这个状态。"""

    in_string: bool = False
    escaped: bool = False

    def feed(self, text: str) -> None:
        for char in text:
            if self.escaped:
                self.escaped = False
            elif self.in_string and char == "\\":
                self.escaped = True
            elif char == '"':
                self.in_string = not self.in_string


def _reject_constant(name: str) -> object:
    raise ValueError(name)


def json_template_ok(template: str) -> bool:
    """引号内的占位符换成空串、裸占位符换成 null 后能解析成 JSON（NaN、Infinity 不算）。"""
    scan = _JsonScan()
    pieces: list[str] = []
    for segment in parse_template(template):
        if isinstance(segment, TextSegment):
            scan.feed(segment.text)
            pieces.append(segment.text)
        elif scan.escaped:
            return False
        else:
            pieces.append(_IN_STRING_VALUE if scan.in_string else _BARE_VALUE)
    try:
        json.loads("".join(pieces), parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return False
    return True
