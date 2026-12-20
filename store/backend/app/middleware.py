"""store-api 原生 ASGI 请求上下文、X-Request-ID 与结构化日志中间件。"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
import time
import uuid
from datetime import UTC, datetime

from starlette.types import ASGIApp, Message, Receive, Scope, Send

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")
access_logger = logging.getLogger("store.access")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        req_id = request_id_var.get()
        if req_id:
            payload["request_id"] = req_id
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO", *, json_output: bool = False) -> None:
    handler = logging.StreamHandler(sys.stdout)
    if json_output:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-5s [%(name)s] %(message)s")
        )
    logging.basicConfig(level=level.upper(), handlers=[handler], force=True)


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = list(scope.get("headers", []))
        incoming = next(
            (v.decode("latin-1").strip() for k, v in headers if k.lower() == b"x-request-id"),
            "",
        )
        req_id = incoming[:64] if incoming and incoming.isascii() else uuid.uuid4().hex
        token = request_id_var.set(req_id)
        start = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                resp_headers = list(message.get("headers", []))
                resp_headers.append((b"x-request-id", req_id.encode("ascii")))
                resp_headers.append((b"x-content-type-options", b"nosniff"))
                message["headers"] = resp_headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            path = str(scope.get("path", "/"))
            if not path.endswith(("/livez", "/healthz")):
                access_logger.info(
                    "%s %s -> %s (%.1fms)",
                    scope.get("method", "GET"),
                    path,
                    status_code,
                    (time.perf_counter() - start) * 1000.0,
                )
            request_id_var.reset(token)
