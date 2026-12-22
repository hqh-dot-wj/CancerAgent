"""MCP 客户端用的 httpx2 客户端（docs/design/toolhub-v1.md 4.1）。

- 出网：配了 EGRESS_PROXY_URL 就经代理；只有开发环境允许不配（Settings 校验），这时直连并钉住
  校验过的 IP：请求地址换成 IP，Host 头和 TLS 的 SNI、证书校验仍用原主机名，DNS 重绑定换不了目标；
- trust_env=False，不读环境变量里的代理和证书；verify 用系统信任库，配了 TOOLHUB_CA_BUNDLE 时
  另加载这个私有 CA；
- 超时：建连、写、等连接池用设置里的值；读超时按每次调用设置（CallProbe.read_timeout）；
- 响应体解压后计数，超过 TOOLHUB_MCP_MAX_RESPONSE_BYTES 就中断（SDK 只限 SSE 的单个事件）；
- CallProbe：一次调用（或一次连接）期间看到的 HTTP 状态码和「响应过大」，错误映射靠它区分
  401/403、407、5xx（SDK 把没有 JSON-RPC 错误体的非 2xx 一律报成 INTERNAL_ERROR）。

SDK 把发请求的协程放在调用方上下文的副本里跑（mcp/shared/_context_streams.py），
所以在调用方设的 ContextVar 在这里读得到。
"""

from __future__ import annotations

import ssl
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache

import httpx2

from app.core.config import Settings
from app.toolhub.execution.egress import CheckedTarget

__all__ = [
    "AUTH_FAILURE_STATUSES",
    "PROXY_DENIED_STATUS",
    "CallProbe",
    "GuardedTransport",
    "PinnedTransport",
    "ResponseTooLargeError",
    "build_http_client",
    "current_probe",
    "probing",
]

AUTH_FAILURE_STATUSES = frozenset({401, 403})
PROXY_DENIED_STATUS = 407
SERVER_ERROR_MIN = 500
# 解压后的内容重新交给 SDK：这几个头描述的是原始编码的响应体，留着 httpx2 会再解一次
_STALE_HEADERS = frozenset({"content-encoding", "content-length", "transfer-encoding"})
_DEFAULT_PORTS = {"https": 443, "http": 80}

_PROBE: ContextVar[CallProbe | None] = ContextVar("toolhub_mcp_probe", default=None)


@dataclass(slots=True)
class CallProbe:
    """一次调用期间的观察：状态码按到达顺序记，响应过大时置 too_large。"""

    read_timeout: float | None = None
    statuses: list[int] = field(default_factory=list)
    too_large: bool = False

    def auth_failed(self) -> bool:
        return any(status in AUTH_FAILURE_STATUSES for status in self.statuses)

    def proxy_denied(self) -> bool:
        return PROXY_DENIED_STATUS in self.statuses

    def server_failed(self) -> bool:
        return any(status >= SERVER_ERROR_MIN for status in self.statuses)

    def last_error_status(self) -> int | None:
        failed = [status for status in self.statuses if status >= httpx2.codes.BAD_REQUEST]
        return failed[-1] if failed else None


def current_probe() -> CallProbe | None:
    return _PROBE.get()


@contextmanager
def probing(probe: CallProbe) -> Iterator[CallProbe]:
    """在这段代码（和它发出的 SDK 请求）里记状态码、按 probe.read_timeout 设读超时。"""
    token = _PROBE.set(probe)
    try:
        yield probe
    finally:
        _PROBE.reset(token)


class ResponseTooLargeError(httpx2.ReadError):
    """响应体超过上限。是 httpx2.RequestError 的子类：SDK 在 keep_open_on_network_error 下
    把它作为 ConnectionClosedError 的 __cause__ 交回调用方。"""


class _LimitedStream(httpx2.AsyncByteStream):
    """按解压后的字节数计数；超过上限时中断并标记 probe。"""

    def __init__(self, source: httpx2.Response, limit: int, probe: CallProbe | None) -> None:
        self._source = source
        self._limit = limit
        self._probe = probe

    async def __aiter__(self) -> AsyncIterator[bytes]:
        total = 0
        async for chunk in self._source.aiter_bytes():
            total += len(chunk)
            if total > self._limit:
                _mark_too_large(self._probe)
                raise ResponseTooLargeError(f"响应体超过 {self._limit} 字节")
            yield chunk

    async def aclose(self) -> None:
        await self._source.aclose()


def _mark_too_large(probe: CallProbe | None) -> None:
    if probe is not None:
        probe.too_large = True


def _declared_length(headers: httpx2.Headers) -> int | None:
    raw = headers.get("content-length", "").strip()
    return int(raw) if raw.isascii() and raw.isdigit() else None


def _with_read_timeout(request: httpx2.Request, probe: CallProbe | None) -> None:
    if probe is None or probe.read_timeout is None:
        return
    timeouts = dict(request.extensions.get("timeout", {}))
    timeouts["read"] = probe.read_timeout
    request.extensions = {**request.extensions, "timeout": timeouts}


class GuardedTransport(httpx2.AsyncBaseTransport):
    """外层传输：按调用设读超时、记状态码、限制响应体大小（解压后计数）。"""

    def __init__(self, inner: httpx2.AsyncBaseTransport, *, max_response_bytes: int) -> None:
        self._inner = inner
        self._limit = max_response_bytes

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        probe = _PROBE.get()
        _with_read_timeout(request, probe)
        response = await self._inner.handle_async_request(request)
        if probe is not None:
            probe.statuses.append(response.status_code)
        declared = _declared_length(response.headers)
        if declared is not None and declared > self._limit:
            await response.aclose()
            _mark_too_large(probe)
            raise ResponseTooLargeError(f"响应体声明了 {declared} 字节，超过 {self._limit}")
        source = httpx2.Response(
            status_code=response.status_code, headers=response.headers, stream=response.stream
        )
        headers = [
            (name, value)
            for name, value in response.headers.multi_items()
            if name.lower() not in _STALE_HEADERS
        ]
        return httpx2.Response(
            status_code=response.status_code,
            headers=headers,
            stream=_LimitedStream(source, self._limit, probe),
            extensions=response.extensions,
            request=request,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()


class PinnedTransport(httpx2.AsyncBaseTransport):
    """直连（只限开发环境）：只连校验过的源，按 resolved_ips 依次建连。"""

    def __init__(self, inner: httpx2.AsyncBaseTransport, target: CheckedTarget) -> None:
        self._inner = inner
        self._target = target

    def _same_origin(self, url: httpx2.URL) -> bool:
        host = url.raw_host.decode("ascii").lower().rstrip(".")
        port = url.port or _DEFAULT_PORTS.get(url.scheme)
        target = self._target
        return (url.scheme, host, port) == (target.scheme, target.host, target.port)

    def _pinned(self, request: httpx2.Request, ip: str) -> httpx2.Request:
        return httpx2.Request(
            request.method,
            request.url.copy_with(host=ip),
            headers=request.headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": self._target.host},
        )

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if not self._same_origin(request.url):
            raise httpx2.ConnectError("只能连接注册时校验过的服务地址", request=request)
        failure: httpx2.TransportError | None = None
        # 候选 IP 依次试，连上一个就返回；建连失败时请求体还没发出去，换 IP 重试是安全的
        for ip in self._target.resolved_ips:
            try:
                return await self._inner.handle_async_request(self._pinned(request, ip))
            except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
                failure = exc
        raise httpx2.ConnectError("服务地址解析出的 IP 都连不上", request=request) from failure

    async def aclose(self) -> None:
        await self._inner.aclose()


@lru_cache(maxsize=4)
def _private_ca_context(ca_bundle: str) -> ssl.SSLContext:
    """系统信任库再加私有 CA；同一个文件只加载一次，SSLContext 可以被多个连接共用。"""
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=ca_bundle)
    return context


def _verify(settings: Settings) -> ssl.SSLContext | bool:
    bundle = settings.toolhub_ca_bundle
    return _private_ca_context(bundle) if bundle else True


def _inner_transport(settings: Settings, target: CheckedTarget) -> httpx2.AsyncBaseTransport:
    verify = _verify(settings)
    if settings.egress_proxy_url:
        return httpx2.AsyncHTTPTransport(
            verify=verify, trust_env=False, proxy=settings.egress_proxy_url
        )
    return PinnedTransport(httpx2.AsyncHTTPTransport(verify=verify, trust_env=False), target)


def build_http_client(
    settings: Settings,
    *,
    target: CheckedTarget,
    headers: Sequence[tuple[str, str]],
    read_timeout: float,
) -> httpx2.AsyncClient:
    """连一个 MCP 服务用的 httpx2 客户端；read_timeout 是没有设 CallProbe 的请求的读超时
    （连接、旧协议的 GET 流）。调用方负责 async with 关闭它。"""
    timeout = httpx2.Timeout(
        connect=settings.toolhub_mcp_connect_timeout_seconds,
        read=read_timeout,
        write=settings.toolhub_mcp_write_timeout_seconds,
        pool=settings.toolhub_mcp_pool_timeout_seconds,
    )
    transport = GuardedTransport(
        _inner_transport(settings, target),
        max_response_bytes=settings.toolhub_mcp_max_response_bytes,
    )
    return httpx2.AsyncClient(
        transport=transport,
        headers=list(headers),
        timeout=timeout,
        trust_env=False,
        follow_redirects=False,
    )
