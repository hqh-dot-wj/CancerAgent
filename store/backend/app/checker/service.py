"""store-checker 的 HTTP 服务（docs/design/store-v1.md 4.1、4.6）。

    uvicorn --factory app.checker.service:create_app --host 0.0.0.0 --port 8003

- POST /v1/checks：请求体是制品的原始字节，响应是 CheckReport。没有结论时返回 5xx，由任务重试；
- GET /healthz。

它自己不解析包，每次检查另起一个进程。不连数据库，不需要任何密钥；没有登录，只让 store-worker 访问
由部署时的网络隔离保证。
"""

from __future__ import annotations

import asyncio
from http import HTTPStatus

from fastapi import FastAPI, Request

from app.checker.contracts import PACKAGE_MAX_BYTES, CheckReport
from app.checker.launch import check_in_process
from app.checker.report import CheckFailedError, CheckTimeoutError
from app.checker.settings import CheckerSettings
from app.errors import StoreError, register_error_handlers
from app.middleware import RequestContextMiddleware, configure_logging

CONCURRENT_CHECKS = 2


def _error(status: HTTPStatus, code: str, title: str) -> StoreError:
    return StoreError(status_code=status, code=code, title=title)


async def _read_package(request: Request) -> bytes:
    received = bytearray()
    async for chunk in request.stream():
        received += chunk
        if len(received) > PACKAGE_MAX_BYTES:
            raise _error(HTTPStatus.CONTENT_TOO_LARGE, "PACKAGE_TOO_LARGE", "制品太大")
    return bytes(received)


async def _check(package: bytes, settings: CheckerSettings) -> CheckReport:
    try:
        return await check_in_process(package, settings)
    except CheckTimeoutError as exc:
        raise _error(HTTPStatus.GATEWAY_TIMEOUT, "CHECK_TIMEOUT", str(exc)) from exc
    except CheckFailedError as exc:
        raise _error(HTTPStatus.INTERNAL_SERVER_ERROR, "CHECK_FAILED", str(exc)) from exc


def create_app(settings: CheckerSettings | None = None) -> FastAPI:
    active = settings if settings is not None else CheckerSettings()
    configure_logging(json_output=active.app_env == "prod")
    app = FastAPI(title="Agent Platform Store Checker", openapi_url=None)
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)
    slots = asyncio.Semaphore(CONCURRENT_CHECKS)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/checks")
    async def run_check(request: Request) -> CheckReport:
        package = await _read_package(request)
        async with slots:
            if await request.is_disconnected():
                # 排队的时候 store-worker 已经等超时了，不用再查
                raise _error(HTTPStatus.SERVICE_UNAVAILABLE, "CLIENT_GONE", "请求方已经断开")
            return await _check(package, active)

    return app
