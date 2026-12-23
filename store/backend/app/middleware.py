"""store-api 原生 ASGI 请求上下文、X-Request-ID 与结构化日志中间件。"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
import time
import uuid
from datetime import UTC, datetime

from starlette.types import ASGIApp, Message, Receive, Scope, Send

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")
access_logger = logging.getLogger("store.access")
# 设置密码、接受邀请的链接，令牌在路径里：拿到它就能登录，不能写进日志
TOKEN_PATH = re.compile(r"^(/store/api/v1/(?:account-links|invitations)/)[^/]+")


def loggable_path(path: str) -> str:
    return TOKEN_PATH.sub(r"\1***", path)


def common_headers(request_id: str) -> dict[str, str]:
    """每个响应都带的头。"""
    return {"x-request-id": request_id, "x-content-type-options": "nosniff"}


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
    """请求 ID 用完不还原：每个请求跑在自己的上下文里，串不到别的请求。没处理的异常由最外层的
    ServerErrorMiddleware 写 500，那时这里已经退出，日志和响应还要用它。
    """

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
        request_id_var.set(req_id)
        start = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                added = common_headers(req_id).items()
                message["headers"] = [
                    *message.get("headers", []),
                    *((name.encode("ascii"), value.encode("ascii")) for name, value in added),
                ]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            path = str(scope.get("path", "/"))
            if not path.endswith(("/livez", "/healthz")):
                access_logger.info(
                    "%s %s -> %s (%.1fms)",
                    scope.get("method", "GET"),
                    loggable_path(path),
                    status_code,
                    (time.perf_counter() - start) * 1000.0,
                )
