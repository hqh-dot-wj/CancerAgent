"""沙箱侧的 HTTP/1.1 请求头（docs/design/executor-v1.md 6.2）。都是纯函数。

一个连接只读一个请求头，连末尾的空行不超过 HEAD_MAX_BYTES，只认 ASCII。
只接受 CONNECT host:443；令牌在 Proxy-Authorization: Basic base64("exec:<令牌>") 里。
错误只带状态码和结果分类；错误响应只有状态行和一句短说明，不回显请求头和凭据。
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass, field
from http import HTTPStatus

from app.egress_proxy.logs import BAD_REQUEST
from app.egress_proxy.protocol import PROXY_USER

HEAD_MAX_BYTES = 8 * 1024
HEAD_END = b"\r\n\r\n"
LINE_END = "\r\n"
VERSIONS = frozenset({"HTTP/1.1", "HTTP/1.0"})
REQUEST_LINE_PARTS = 3  # 方法、目标、版本
PORT_MAX_DIGITS = 5
TCHAR = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")  # RFC 9110 的 token：方法名、字段名
FIELD_VALUE = re.compile(r"[\x20-\x7e\t]*")
FOLD_START = (" ", "\t")  # 以空白开头的是已废弃的折行写法
AUTH_FIELD = "proxy-authorization"
BASIC_SCHEME = "basic"
AUTH_CHALLENGE = 'Basic realm="sandbox"'
ESTABLISHED = b"HTTP/1.1 200 Connection established\r\n\r\n"


class Rejected(Exception):
    """请求被拒：status 回给沙箱，result 进日志。不带请求里的任何内容。"""

    def __init__(self, status: HTTPStatus, result: str) -> None:
        super().__init__(result)
        self.status = status
        self.result = result


def bad_request() -> Rejected:
    return Rejected(HTTPStatus.BAD_REQUEST, BAD_REQUEST)


@dataclass(frozen=True, slots=True)
class ProxyRequest:
    method: str
    target: str
    # Proxy-Authorization 的原值；不进 repr，免得被谁打进日志
    authorization: str | None = field(default=None, repr=False)


def parse_head(head: bytes) -> ProxyRequest:
    """解析一个请求头（含末尾的空行）。超长、不是 ASCII、写法不合规都是 400。"""
    if len(head) > HEAD_MAX_BYTES or not head.endswith(HEAD_END) or not head.isascii():
        raise bad_request()
    request_line, *lines = head.removesuffix(HEAD_END).decode("ascii").split(LINE_END)
    parts = request_line.split(" ")
    if len(parts) != REQUEST_LINE_PARTS:
        raise bad_request()
    method, target, version = parts
    if not TCHAR.fullmatch(method) or not target.isprintable() or version not in VERSIONS:
        raise bad_request()
    return ProxyRequest(method=method, target=target, authorization=_authorization(lines))


def _authorization(lines: list[str]) -> str | None:
    """Proxy-Authorization 的值。没有、或者出现不止一次（解不开）都返回 None。"""
    found: list[str] = []
    for line in lines:
        name, sep, value = line.partition(":")
        value = value.strip(" \t")
        if line.startswith(FOLD_START) or not sep or not TCHAR.fullmatch(name):
            raise bad_request()
        if not FIELD_VALUE.fullmatch(value):
            raise bad_request()
        if name.lower() == AUTH_FIELD:
            found.append(value)
    return found[0] if len(found) == 1 else None


def proxy_token(authorization: str | None) -> str | None:
    """从 Basic base64("exec:<令牌>") 里取令牌。用户名不是 exec、解不开的都返回 None。"""
    if authorization is None:
        return None
    scheme, _, encoded = authorization.partition(" ")
    if scheme.lower() != BASIC_SCHEME:
        return None
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("ascii")
    except ValueError:  # binascii.Error、UnicodeDecodeError 都是 ValueError
        return None
    user, sep, token = decoded.partition(":")
    if user != PROXY_USER or not sep or not token:
        return None
    return token


def token_digest(token: str) -> str:
    """令牌按 ASCII 编码后的 SHA-256，小写 hex，同 EgressGrant.token_sha256。"""
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def parse_authority(target: str) -> tuple[str, int]:
    """CONNECT 的目标 host:port。[v6]:port 原样留着方括号，交给 policy 判成 IP。"""
    host, sep, port = target.rpartition(":")
    if not sep or not host or not port.isdigit() or len(port) > PORT_MAX_DIGITS:
        raise bad_request()
    return host, int(port)


def error_response(status: HTTPStatus, message: str) -> bytes:
    """状态行加一句短说明；407 另带 Proxy-Authenticate。"""
    body = f"{message}\n".encode()
    lines = [
        f"HTTP/1.1 {status.value} {status.phrase}",
        "Content-Type: text/plain; charset=utf-8",
        f"Content-Length: {len(body)}",
        "Connection: close",
    ]
    if status is HTTPStatus.PROXY_AUTHENTICATION_REQUIRED:
        lines.append(f"Proxy-Authenticate: {AUTH_CHALLENGE}")
    return (LINE_END.join(lines) + LINE_END * 2).encode("ascii") + body
