"""工具执行服务（executor）FastAPI 入口。

只接受平台的 mTLS 请求（serve.py 里 uvicorn 终结 TLS），部署在独立主机，不持有业务数据库凭据。
lifespan 里装配驱动、预热池和清扫（service.py）；/readyz 返回自检结果和各池的空闲数。
支持基于 HTTP Content Negotiation 的 JSON / Protobuf 双协议响应。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI, Request, Response
from pydantic import BaseModel

from app.api import router as executions_router
from app.config import ExecutorSettings, get_settings
from app.errors import register_error_handlers
from app.generated.executor.v1 import executor_pb2
from app.middleware import RequestContextMiddleware, configure_logging
from app.sandbox.driver import SandboxDriver
from app.sandbox.selfcheck import VersionReader, read_runsc_version
from app.service import DEFAULT_KILL_GRACE_S, ExecutorService, build_driver
from app.transport import encode_proto_response

HTTP_OK = 200
HTTP_SERVICE_UNAVAILABLE = 503
SERVICE_NAME = "agent-platform-executor"

Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]


class PoolView(BaseModel):
    key: str
    idle: int


class HealthResponse(BaseModel):
    """executor 健康与探针响应（OpenAPI 文档视图）。"""

    status: str
    service: str
    version: str
    runtime: str
    problems: list[str] = []
    pools: list[PoolView] = []


def _lifespan(
    active: ExecutorSettings,
    *,
    driver: SandboxDriver | None,
    read_version: VersionReader,
    kill_grace_s: float,
) -> Lifespan:
    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        configure_logging(
            active.log_level,
            json_output=active.log_json or active.app_env == "prod",
        )
        service = ExecutorService(
            active,
            driver if driver is not None else build_driver(active),
            kill_grace_s=kill_grace_s,
        )
        app_instance.state.settings = active
        app_instance.state.service = service
        try:
            await service.start(read_version=read_version)
            yield
        finally:
            await service.close()

    return lifespan


def _register_probes(application: FastAPI, active: ExecutorSettings) -> None:
    def build_health(status_text: str) -> executor_pb2.HealthCheckResponse:
        return executor_pb2.HealthCheckResponse(
            status=status_text,
            service=SERVICE_NAME,
            version=application.version,
            runtime=active.sandbox_runtime,
        )

    @application.get("/livez", response_model=HealthResponse, tags=["system"])
    async def livez(request: Request) -> Response:
        return encode_proto_response(request, build_health("alive"))

    @application.get("/healthz", response_model=HealthResponse, tags=["system"])
    async def healthz(request: Request) -> Response:
        return encode_proto_response(request, build_health("ok"))

    @application.get("/readyz", response_model=HealthResponse, tags=["system"])
    async def readyz(request: Request) -> Response:
        service: ExecutorService = request.app.state.service
        health = build_health("ready" if service.ready else "not_ready")
        health.problems.extend(service.problems)
        health.pools.extend(service.pool_status())
        status_code = HTTP_OK if service.ready else HTTP_SERVICE_UNAVAILABLE
        return encode_proto_response(request, health, status_code=status_code)


def create_app(
    *,
    settings: ExecutorSettings | None = None,
    driver: SandboxDriver | None = None,
    read_version: VersionReader = read_runsc_version,
    kill_grace_s: float = DEFAULT_KILL_GRACE_S,
) -> FastAPI:
    """driver、read_version、kill_grace_s 只给测试换。"""
    active = settings if settings is not None else get_settings()
    application = FastAPI(
        title="Agent Platform Executor Service",
        version=active.app_version,
        description="工具与技能沙箱执行服务（独立部署，支持 JSON / Protobuf 协议协商）",
        lifespan=_lifespan(
            active, driver=driver, read_version=read_version, kill_grace_s=kill_grace_s
        ),
    )
    application.add_middleware(RequestContextMiddleware)
    register_error_handlers(application)
    application.include_router(executions_router)
    _register_probes(application, active)
    return application


app = create_app()
