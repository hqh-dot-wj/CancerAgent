"""工具执行服务（executor）FastAPI 入口。

仅接受平台 API 的 mTLS 请求，部署在独立主机，不持有业务数据库凭据。
支持基于 HTTP Content Negotiation 的 JSON / Protobuf 双协议响应。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from pydantic import BaseModel

from app.config import ExecutorSettings, get_settings
from app.errors import register_error_handlers
from app.generated.executor.v1 import executor_pb2
from app.middleware import RequestContextMiddleware, configure_logging
from app.transport import encode_proto_response


class HealthResponse(BaseModel):
    """executor 健康与探针响应（OpenAPI 文档视图）。"""

    status: str
    service: str
    version: str
    runtime: str


def create_app(*, settings: ExecutorSettings | None = None) -> FastAPI:
    active = settings if settings is not None else get_settings()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        configure_logging(
            active.log_level,
            json_output=active.log_json or active.app_env == "prod",
        )
        app_instance.state.settings = active
        yield

    application = FastAPI(
        title="Agent Platform Executor Service",
        version=active.app_version,
        description="工具与技能沙箱执行服务（独立部署，支持 JSON / Protobuf 协议协商）",
        lifespan=lifespan,
    )
    application.add_middleware(RequestContextMiddleware)
    register_error_handlers(application)

    def _build_health(status_text: str) -> executor_pb2.HealthCheckResponse:
        return executor_pb2.HealthCheckResponse(
            status=status_text,
            service="agent-platform-executor",
            version=application.version,
            runtime=active.sandbox_runtime,
        )

    @application.get("/livez", response_model=HealthResponse, tags=["system"])
    async def livez(request: Request) -> Response:
        return encode_proto_response(request, _build_health("alive"))

    @application.get("/healthz", response_model=HealthResponse, tags=["system"])
    async def healthz(request: Request) -> Response:
        return encode_proto_response(request, _build_health("ok"))

    @application.get("/readyz", response_model=HealthResponse, tags=["system"])
    async def readyz(request: Request) -> Response:
        return encode_proto_response(request, _build_health("ready"))

    return application


app = create_app()
