"""原生 ASGI 请求上下文、安全响应头、访问日志与 Prometheus 指标中间件。

选用纯 ASGI 实现而非 BaseHTTPMiddleware，避免缓冲 SSE 流式响应与干扰断线取消信号。
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import MutableSequence

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import actor_id_var, request_id_var
from app.core.request_context import warn_if_forwarded_ignored
from app.core.telemetry import TelemetryManager

logger = logging.getLogger("app.access")
_QUIET_PATHS = frozenset({"/livez", "/healthz", "/metrics"})
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def _get_header(headers: list[tuple[bytes, bytes]], name: bytes) -> str | None:
    target = name.lower()
    for k, v in headers:
        if k.lower() == target:
            return v.decode("latin-1").strip()
    return None


def _request_id(headers: list[tuple[bytes, bytes]]) -> str:
    """沿用调用方传来的 X-Request-ID；含非法字符（防日志注入）或缺失时换成新的 UUID。"""
    incoming = _get_header(headers, b"x-request-id")
    return incoming if incoming and _SAFE_REQUEST_ID_RE.fullmatch(incoming) else uuid.uuid4().hex


def _upsert_header(headers: MutableSequence[tuple[bytes, bytes]], key: bytes, value: bytes) -> None:
    target = key.lower()
    for idx, (k, _) in enumerate(headers):
        if k.lower() == target:
            headers[idx] = (key, value)
            return
    headers.append((key, value))


class RequestContextMiddleware:
    """注入 X-Request-ID、安全响应头、访问日志与指标统计的原生 ASGI 中间件。"""

    def __init__(self, app: ASGIApp, *, telemetry: TelemetryManager | None = None) -> None:
        self.app = app
        self._telemetry = telemetry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        warn_if_forwarded_ignored(scope)
        req_id = _request_id(list(scope.get("headers", [])))
        method = str(scope.get("method", "GET"))
        path = str(scope.get("path", "/"))

        req_token = request_id_var.set(req_id)
        actor_token = actor_id_var.set("")
        start = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                resp_headers = list(message.get("headers", []))
                _upsert_header(resp_headers, b"x-request-id", req_id.encode("ascii"))
                _upsert_header(resp_headers, b"x-content-type-options", b"nosniff")
                _upsert_header(resp_headers, b"x-frame-options", b"DENY")
                _upsert_header(resp_headers, b"referrer-policy", b"strict-origin-when-cross-origin")
                message["headers"] = resp_headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration = time.perf_counter() - start
            telemetry = self._telemetry
            if telemetry is None:
                asgi_app = scope.get("app")
                telemetry = getattr(getattr(asgi_app, "state", None), "telemetry", None)

            if telemetry is not None:
                route = scope.get("route")
                metric_path = getattr(route, "path", None) or (
                    path if path in _QUIET_PATHS else "__unmatched__"
                )
                telemetry.http_requests_total.labels(
                    method=method,
                    path=metric_path,
                    status=str(status_code),
                ).inc()
                telemetry.http_request_duration_seconds.labels(
                    method=method,
                    path=metric_path,
                ).observe(duration)

            if path not in _QUIET_PATHS:
                logger.info(
                    "%s %s -> %s (%.1fms)",
                    method,
                    path,
                    status_code,
                    duration * 1000.0,
                )

            request_id_var.reset(req_token)
            actor_id_var.reset(actor_token)
