"""工具与技能仓库后端服务（store-api）FastAPI 入口。

路径前缀约定（见 docs/architecture.md 附录 B）：/store/api/v1
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.config import StoreSettings, get_settings
from app.database import StoreDatabaseManager
from app.errors import register_error_handlers
from app.middleware import RequestContextMiddleware, configure_logging

ReadinessCheckFn = Callable[[], Awaitable[dict[str, Any]]]


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str


class ReadinessResponse(BaseModel):
    status: str
    service: str
    checks: dict[str, dict[str, Any]]


def create_app(
    *,
    settings: StoreSettings | None = None,
    validate_settings_on_startup: bool = True,
    readiness_checks: dict[str, ReadinessCheckFn] | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        db_mgr: StoreDatabaseManager | None = None
        if validate_settings_on_startup:
            active = settings if settings is not None else get_settings()
            app_instance.state.settings = active
            configure_logging(
                active.log_level,
                json_output=active.log_json or active.app_env == "prod",
            )
            db_mgr = StoreDatabaseManager(active)
            app_instance.state.db = db_mgr
            app_instance.state.readiness_checks = (
                dict(readiness_checks)
                if readiness_checks is not None
                else {"postgres": db_mgr.check_health}
            )
        else:
            app_instance.state.readiness_checks = (
                dict(readiness_checks) if readiness_checks is not None else {}
            )

        try:
            yield
        finally:
            if db_mgr is not None:
                await db_mgr.dispose()

    application = FastAPI(
        title="Agent Platform Store API",
        version=settings.app_version if settings is not None else "0.1.0",
        description="工具与技能仓库服务（发布、审核、TUF 签名索引、吊销）",
        lifespan=lifespan,
    )
    if settings is not None:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list(),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-Request-ID"],
        )
    application.add_middleware(RequestContextMiddleware)
    register_error_handlers(application)

    @application.get("/store/api/v1/livez", response_model=HealthResponse, tags=["system"])
    async def livez() -> HealthResponse:
        return HealthResponse(
            status="alive",
            service="agent-platform-store-api",
            version=application.version,
        )

    @application.get("/store/api/v1/healthz", response_model=HealthResponse, tags=["system"])
    async def healthz() -> HealthResponse:
        return HealthResponse(
            status="ok",
            service="agent-platform-store-api",
            version=application.version,
        )

    @application.get(
        "/store/api/v1/readyz",
        response_model=ReadinessResponse,
        responses={503: {"model": ReadinessResponse}},
        tags=["system"],
    )
    async def readyz() -> Response:
        checks: dict[str, ReadinessCheckFn] = getattr(application.state, "readiness_checks", {})
        results: dict[str, dict[str, Any]] = {}
        all_ok = True
        for name, fn in checks.items():
            try:
                results[name] = await fn()
            except Exception as exc:
                all_ok = False
                results[name] = {"status": "error", "error": str(exc)}

        payload = ReadinessResponse(
            status="ready" if all_ok else "not_ready",
            service="agent-platform-store-api",
            checks=results,
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK if all_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(),
        )

    return application


app = create_app()
