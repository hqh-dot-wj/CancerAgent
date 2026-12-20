"""业务级韧性出站 HTTP 客户端（SSRF 防护 + 指数退避重试 + 熔断器 + SSE 流式 + mTLS）。

对齐 docs/architecture.md 第 6、9.1、9.4、10.5、11.3、11.4、12.1 节：
- 仅对 429 / 5xx / 超时 / 传输层故障重试，支持带抖动指数退避与 Retry-After 头解析；
- 内置三态熔断器（closed / open / half_open），防止上游模型或外部 API 故障引发级联雪崩；
- 内置符合 WHATWG 规范的异步 SSE 事件流解析器（供模型流式对话与 MCP Streamable HTTP 使用）；
- 默认启用 SSRF 校验、逐跳防绕过重定向与最大响应体字节数保护；
- 支持 mTLS 双向证书配置（供 platform -> executor 独立主机调用）。
"""

from __future__ import annotations

import asyncio
import logging
import random
import ssl
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from opentelemetry import trace

from app.core.errors import AppError
from app.core.http_safety import (
    HostResolver,
    IPNetwork,
    ResponseTooLargeError,
    SSRFBlockedError,
    build_pinned_async_client,
    pinned_dns_context,
    send_with_safe_redirects,
    validate_and_resolve_outbound_url,
)
from app.core.logging import request_id_var
from app.core.utils.json_util import dumps_bytes, loads

logger = logging.getLogger("app.http_client")
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


class UpstreamServiceError(AppError):
    """上游外部服务（模型供应商 / MCP / executor / 网页）调用失败异常。"""

    def __init__(
        self,
        *,
        status_code: int = 502,
        code: str = "UPSTREAM_ERROR",
        title: str = "上游服务调用失败",
        detail: str | None = None,
        upstream_status: int | None = None,
        upstream_body: bytes = b"",
        retry_after_header: str | None = None,
    ) -> None:
        super().__init__(
            status_code=status_code,
            code=code,
            title=title,
            detail=detail,
            error_type="https://agent-platform.internal/problems/upstream-error",
        )
        self.upstream_status = upstream_status
        self.upstream_body = upstream_body
        self.retry_after_header = retry_after_header


class CircuitOpenError(UpstreamServiceError):
    """熔断器处于开启状态，快速拒绝请求。"""

    def __init__(self, name: str, retry_after_seconds: float) -> None:
        super().__init__(
            status_code=503,
            code="CIRCUIT_OPEN",
            title="上游服务暂时熔断",
            detail=f"上游 {name} 连续异常已触发熔断，请约 {retry_after_seconds:.1f}s 后重试",
        )


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """重试退避策略。"""

    max_attempts: int = 3
    base_delay_seconds: float = 0.5
    max_delay_seconds: float = 15.0
    jitter_ratio: float = 0.25

    def compute_delay(self, attempt: int, *, retry_after_header: str | None = None) -> float:
        if retry_after_header:
            try:
                parsed = float(retry_after_header.strip())
                if parsed >= 0:
                    return min(parsed, self.max_delay_seconds)
            except ValueError:
                pass
        raw = min(self.base_delay_seconds * (2 ** max(0, attempt - 1)), self.max_delay_seconds)
        if self.jitter_ratio <= 0:
            return raw
        low = max(0.0, raw * (1.0 - self.jitter_ratio))
        high = min(self.max_delay_seconds, raw * (1.0 + self.jitter_ratio))
        return random.uniform(low, high)  # noqa: S311


class CircuitBreaker:
    """按上游维度隔离的三态熔断器。"""

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 30.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.name = name
        self._failure_threshold = max(1, failure_threshold)
        self._recovery_timeout = max(1.0, recovery_timeout_seconds)
        self._clock = clock or time.monotonic
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def state(self) -> str:
        if self._opened_at is None:
            return "closed"
        if (self._clock() - self._opened_at) >= self._recovery_timeout:
            return "half_open"
        return "open"

    def ensure_allowed(self) -> None:
        if self._opened_at is None:
            return
        elapsed = self._clock() - self._opened_at
        if elapsed < self._recovery_timeout:
            raise CircuitOpenError(self.name, self._recovery_timeout - elapsed)

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        self._failures += 1
        if self._failures >= self._failure_threshold:
            self._opened_at = self._clock()


@dataclass(frozen=True, slots=True)
class MTLSConfig:
    """mTLS 双向认证证书路径（用于 platform -> executor）。"""

    ca_bundle_path: str
    client_cert_path: str
    client_key_path: str

    def build_ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context(cafile=self.ca_bundle_path)
        ctx.load_cert_chain(certfile=self.client_cert_path, keyfile=self.client_key_path)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx


@dataclass(frozen=True, slots=True)
class SSEMessage:
    """上游 SSE 事件流解析出的单条事件。"""

    event: str
    data: str
    id: str | None = None


def _inject_trace_headers(headers: dict[str, str]) -> dict[str, str]:
    merged = dict(headers)
    req_id = request_id_var.get()
    if req_id and "x-request-id" not in {k.lower() for k in merged}:
        merged["X-Request-ID"] = req_id

    span_ctx = trace.get_current_span().get_span_context()
    if span_ctx and span_ctx.is_valid and "traceparent" not in {k.lower() for k in merged}:
        flags = "01" if span_ctx.trace_flags.sampled else "00"
        merged["traceparent"] = f"00-{span_ctx.trace_id:032x}-{span_ctx.span_id:016x}-{flags}"
    return merged


def encode_multipart_formdata(
    *,
    fields: Mapping[str, str] = (),  # type: ignore[assignment]
    files: Sequence[tuple[str, str, bytes, str]] = (),
) -> tuple[bytes, str]:
    """编码标准 RFC 7578 multipart/form-data 请求体（确定性字节流，支持重试与请求体签名）。

    files 元素格式：(form_field_name, filename, raw_bytes, mime_type)。
    """
    boundary = f"----AgentPlatformBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    field_map = dict(fields) if fields else {}

    for key, val in field_map.items():
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode())
        chunks.append(val.encode("utf-8"))
        chunks.append(b"\r\n")

    for field_name, filename, raw_bytes, mime_type in files:
        safe_name = filename.replace('"', "_").replace("\r", "").replace("\n", "")
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(
            (
                f'Content-Disposition: form-data; name="{field_name}"; '
                f'filename="{safe_name}"\r\n'
                f"Content-Type: {mime_type}\r\n\r\n"
            ).encode()
        )
        chunks.append(raw_bytes)
        chunks.append(b"\r\n")

    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class ResilientHttpClient:
    """统一业务出站 HTTP 客户端，集 SSRF、重试、熔断、SSE 流式、限长与 mTLS 于一体。"""

    def __init__(
        self,
        *,
        service_name: str = "external",
        base_url: str = "",
        proxy_url: str | None = None,
        allow_private: bool = False,
        allowed_domains: Sequence[str] | None = None,
        allowed_cidrs: Sequence[IPNetwork] | None = None,
        require_explicit_cidr: bool = False,
        timeout_seconds: float = 30.0,
        connect_timeout_seconds: float = 5.0,
        max_redirects: int = 5,
        max_response_bytes: int = 10 * 1024 * 1024,
        retry_policy: RetryPolicy | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        mtls: MTLSConfig | None = None,
        default_headers: dict[str, str] | None = None,
        resolver: HostResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._service_name = service_name
        self._base_url = base_url.rstrip("/")
        self._allow_private = allow_private
        self._allowed_domains = tuple(allowed_domains) if allowed_domains is not None else None
        self._allowed_cidrs = tuple(allowed_cidrs) if allowed_cidrs is not None else None
        self._require_explicit_cidr = require_explicit_cidr
        self._max_redirects = max_redirects
        self._max_response_bytes = max_response_bytes
        self._retry = retry_policy or RetryPolicy()
        self._breaker = circuit_breaker
        self._default_headers = dict(default_headers or {})
        self._resolver = resolver
        self._sleep = sleep_fn or asyncio.sleep
        self._request_timeout = httpx.Timeout(timeout_seconds, connect=connect_timeout_seconds)

        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            verify: bool | ssl.SSLContext = mtls.build_ssl_context() if mtls is not None else True
            self._client = build_pinned_async_client(
                proxy_url=proxy_url,
                verify=verify,
                timeout=self._request_timeout,
                transport=transport,
            )
            self._owns_client = True

    def _resolve_url(self, url_or_path: str) -> str:
        if url_or_path.startswith(("http://", "https://")) or not self._base_url:
            return url_or_path
        return f"{self._base_url}/{url_or_path.lstrip('/')}"

    async def _send_with_safe_redirects(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, str] | None,
        content: bytes | None,
    ) -> httpx.Response:
        try:
            return await send_with_safe_redirects(
                self._client,
                method,
                url,
                allow_private=self._allow_private,
                allowed_domains=self._allowed_domains,
                allowed_cidrs=self._allowed_cidrs,
                require_explicit_cidr=self._require_explicit_cidr,
                resolver=self._resolver,
                headers=headers,
                params=params,
                content=content,
                max_redirects=self._max_redirects,
                max_response_bytes=self._max_response_bytes,
                request_timeout=self._request_timeout,
            )
        except ResponseTooLargeError as exc:
            raise UpstreamServiceError(
                status_code=502,
                code="UPSTREAM_RESPONSE_TOO_LARGE",
                title=exc.title,
                detail=exc.detail,
            ) from exc

    async def request(
        self,
        method: str,
        url_or_path: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        content: bytes | None = None,
    ) -> httpx.Response:
        """发送带 SSRF 防护、熔断、指数退避重试与链路透传的 HTTP 请求。"""
        if self._breaker is not None:
            self._breaker.ensure_allowed()

        target_url = self._resolve_url(url_or_path)
        merged_headers = _inject_trace_headers({**self._default_headers, **(headers or {})})
        body_bytes = content
        if json_body is not None:
            body_bytes = dumps_bytes(json_body)
            if "content-type" not in {k.lower() for k in merged_headers}:
                merged_headers["Content-Type"] = "application/json"

        last_exc: Exception | None = None
        last_resp: httpx.Response | None = None

        for attempt in range(1, max(1, self._retry.max_attempts) + 1):
            try:
                resp = await self._send_with_safe_redirects(
                    method,
                    target_url,
                    headers=merged_headers,
                    params=params,
                    content=body_bytes,
                )
            except (SSRFBlockedError, UpstreamServiceError):
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if self._breaker is not None:
                    self._breaker.record_failure()
                if attempt < self._retry.max_attempts:
                    delay = self._retry.compute_delay(attempt)
                    logger.warning(
                        "HTTP %s %s transient error on attempt %d/%d (%s), retrying in %.2fs",
                        method,
                        self._service_name,
                        attempt,
                        self._retry.max_attempts,
                        type(exc).__name__,
                        delay,
                    )
                    await self._sleep(delay)
                    continue
                is_connect_failure = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                is_timeout = isinstance(exc, httpx.TimeoutException) and not is_connect_failure
                raise UpstreamServiceError(
                    status_code=504 if is_timeout else 502,
                    code="UPSTREAM_TIMEOUT" if is_timeout else "UPSTREAM_UNREACHABLE",
                    title="上游服务请求超时或不可达",
                    detail=f"调用 {self._service_name} 失败: {type(exc).__name__}",
                ) from exc

            if resp.status_code in RETRYABLE_STATUS_CODES:
                last_resp = resp
                if self._breaker is not None and resp.status_code >= 500:
                    self._breaker.record_failure()
                if attempt < self._retry.max_attempts:
                    delay = self._retry.compute_delay(
                        attempt,
                        retry_after_header=resp.headers.get("retry-after"),
                    )
                    logger.warning(
                        "HTTP %s %s status=%d on attempt %d/%d, retrying in %.2fs",
                        method,
                        self._service_name,
                        resp.status_code,
                        attempt,
                        self._retry.max_attempts,
                        delay,
                    )
                    await self._sleep(delay)
                    continue
                return resp

            if self._breaker is not None:
                self._breaker.record_success()
            return resp

        if last_resp is not None:
            return last_resp
        raise UpstreamServiceError(detail=f"调用 {self._service_name} 失败: {last_exc}")

    async def get_json(
        self,
        url_or_path: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
    ) -> Any:
        resp = await self.request("GET", url_or_path, headers=headers, params=params)
        if resp.status_code >= 400:
            raise UpstreamServiceError(
                status_code=502,
                code=f"UPSTREAM_HTTP_{resp.status_code}",
                detail=f"{self._service_name} 返回 HTTP {resp.status_code}",
            )
        return loads(resp.content)

    async def post_json(
        self,
        url_or_path: str,
        payload: Any,
        *,
        headers: dict[str, str] | None = None,
    ) -> Any:
        resp = await self.request("POST", url_or_path, headers=headers, json_body=payload)
        if resp.status_code >= 400:
            raise UpstreamServiceError(
                status_code=502,
                code=f"UPSTREAM_HTTP_{resp.status_code}",
                detail=f"{self._service_name} 返回 HTTP {resp.status_code}",
            )
        return loads(resp.content)

    async def stream_sse(
        self,
        method: str,
        url_or_path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
    ) -> AsyncIterator[SSEMessage]:
        """以流式方式消费上游 SSE 响应（逐事件产出，避免整包缓存）。"""
        if self._breaker is not None:
            self._breaker.ensure_allowed()

        target = validate_and_resolve_outbound_url(
            self._resolve_url(url_or_path),
            allow_private=self._allow_private,
            allowed_domains=self._allowed_domains,
            allowed_cidrs=self._allowed_cidrs,
            require_explicit_cidr=self._require_explicit_cidr,
            resolver=self._resolver,
        )
        merged_headers = _inject_trace_headers(
            {"Accept": "text/event-stream", **self._default_headers, **(headers or {})}
        )
        body_bytes: bytes | None = None
        if json_body is not None:
            body_bytes = dumps_bytes(json_body)
            if "content-type" not in {k.lower() for k in merged_headers}:
                merged_headers["Content-Type"] = "application/json"

        stream_cm = self._client.stream(
            method.upper(),
            target.url,
            headers=merged_headers,
            content=body_bytes,
            timeout=self._request_timeout,
        )
        with pinned_dns_context(target):
            resp = await stream_cm.__aenter__()

        try:
            if resp.status_code >= 400:
                if self._breaker is not None and resp.status_code >= 500:
                    self._breaker.record_failure()
                err_body = (await resp.aread())[:8192]
                raise UpstreamServiceError(
                    status_code=502,
                    code=f"UPSTREAM_HTTP_{resp.status_code}",
                    detail=f"流式调用 {self._service_name} 返回 HTTP {resp.status_code}",
                    upstream_status=resp.status_code,
                    upstream_body=err_body,
                    retry_after_header=resp.headers.get("retry-after"),
                )
            if self._breaker is not None:
                self._breaker.record_success()

            event_name = "message"
            event_id: str | None = None
            data_lines: list[str] = []

            async for raw_line in resp.aiter_lines():
                if raw_line == "":
                    if data_lines:
                        yield SSEMessage(
                            event=event_name,
                            data="\n".join(data_lines),
                            id=event_id,
                        )
                        event_name = "message"
                        event_id = None
                        data_lines = []
                    continue
                if raw_line.startswith(":"):
                    continue
                field, _, value = raw_line.partition(":")
                if value.startswith(" "):
                    value = value[1:]
                if field == "event":
                    event_name = value
                elif field == "data":
                    data_lines.append(value)
                elif field == "id":
                    event_id = value

            if data_lines:
                yield SSEMessage(event=event_name, data="\n".join(data_lines), id=event_id)
        except BaseException as exc:
            await stream_cm.__aexit__(type(exc), exc, exc.__traceback__)
            raise
        else:
            await stream_cm.__aexit__(None, None, None)

    async def stream_bytes(
        self,
        method: str,
        url_or_path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        content: bytes | None = None,
        chunk_size: int = 16384,
    ) -> AsyncIterator[tuple[bytes, str]]:
        """以流式二进制分片消费上游媒体响应（如 TTS 语音合成流，不经 JSON 缓冲）。"""
        if self._breaker is not None:
            self._breaker.ensure_allowed()

        target = validate_and_resolve_outbound_url(
            self._resolve_url(url_or_path),
            allow_private=self._allow_private,
            allowed_domains=self._allowed_domains,
            allowed_cidrs=self._allowed_cidrs,
            require_explicit_cidr=self._require_explicit_cidr,
            resolver=self._resolver,
        )
        merged_headers = _inject_trace_headers({**self._default_headers, **(headers or {})})
        body_bytes = content
        if json_body is not None:
            body_bytes = dumps_bytes(json_body)
            if "content-type" not in {k.lower() for k in merged_headers}:
                merged_headers["Content-Type"] = "application/json"

        stream_cm = self._client.stream(
            method.upper(),
            target.url,
            headers=merged_headers,
            content=body_bytes,
            timeout=self._request_timeout,
        )
        with pinned_dns_context(target):
            resp = await stream_cm.__aenter__()

        try:
            if resp.status_code >= 400:
                if self._breaker is not None and resp.status_code >= 500:
                    self._breaker.record_failure()
                err_body = (await resp.aread())[:8192]
                raise UpstreamServiceError(
                    status_code=502,
                    code=f"UPSTREAM_HTTP_{resp.status_code}",
                    detail=f"二进制流调用 {self._service_name} 返回 HTTP {resp.status_code}",
                    upstream_status=resp.status_code,
                    upstream_body=err_body,
                    retry_after_header=resp.headers.get("retry-after"),
                )
            if self._breaker is not None:
                self._breaker.record_success()

            resp_ct = resp.headers.get("content-type", "application/octet-stream")
            async for chunk in resp.aiter_bytes(chunk_size=chunk_size):
                if chunk:
                    yield chunk, resp_ct
        except BaseException as exc:
            await stream_cm.__aexit__(type(exc), exc, exc.__traceback__)
            raise
        else:
            await stream_cm.__aexit__(None, None, None)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> ResilientHttpClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()


class HttpClientPool:
    """按（代理 + 证书校验 + 是否允许内网）维度复用长连接 httpx.AsyncClient 池。"""

    def __init__(
        self,
        *,
        max_connections: int = 200,
        max_keepalive_connections: int = 50,
        keepalive_expiry: float = 30.0,
    ) -> None:
        self._limits = httpx.Limits(
            max_connections=max_connections,
            max_keepalive_connections=max_keepalive_connections,
            keepalive_expiry=keepalive_expiry,
        )
        self._clients: dict[tuple[str | None, str, bool], httpx.AsyncClient] = {}

    def get_client(
        self,
        *,
        proxy_url: str | None = None,
        mtls: MTLSConfig | None = None,
        allow_private: bool = False,
    ) -> httpx.AsyncClient:
        mtls_key = (
            f"{mtls.ca_bundle_path}|{mtls.client_cert_path}|{mtls.client_key_path}"
            if mtls is not None
            else ""
        )
        cache_key = (proxy_url, mtls_key, allow_private)
        client = self._clients.get(cache_key)
        if client is None or client.is_closed:
            verify: bool | ssl.SSLContext = mtls.build_ssl_context() if mtls is not None else True
            client = build_pinned_async_client(
                proxy_url=proxy_url,
                verify=verify,
                limits=self._limits,
            )
            self._clients[cache_key] = client
        return client

    async def aclose(self) -> None:
        clients = list(self._clients.values())
        self._clients.clear()
        for client in clients:
            if not client.is_closed:
                await client.aclose()
