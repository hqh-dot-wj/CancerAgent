"""企业智能体平台 FastAPI 应用工厂、生命周期管理与运维探针。

API 路径前缀约定（见 docs/architecture.md 附录 B）：
- 后台：/api/admin/v1
- 前台：/api/portal/v1
- 开放接口：/api/open/v1

标准运维端点：
- GET /livez   存活探针
- GET /healthz 快速健康探针
- GET /readyz  全依赖深度就绪探针（PostgreSQL+pgvector / Redis / 对象存储）
- GET /metrics Prometheus 指标导出（可通过 METRICS_ENABLED 开关）
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import anyio
from fastapi import FastAPI, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.types import ASGIApp, Receive, Scope, Send

from app.agent.binding_refs import register_agent_toolhub_references
from app.agent.model_refs import register_agent_model_references
from app.agent.router import router as agent_router
from app.core.config import Settings, get_settings
from app.core.crypto import EnvelopeCipher
from app.core.csrf import CSRFMiddleware
from app.core.database import DatabaseManager
from app.core.errors import register_error_handlers
from app.core.http_client import HttpClientPool
from app.core.lifecycle import BackgroundTaskRegistry
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.redis import RedisManager
from app.core.storage import S3StorageClient
from app.core.telemetry import TelemetryManager
from app.core.worker_runtime import CeleryTaskQueue
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRegistry
from app.iam.router import iam_router
from app.iam.sessions import RedisSessionStore
from app.knowledge.model_refs import register_model_references
from app.knowledge.router import router as knowledge_router
from app.knowledge.text import ANALYZER
from app.model_hub.router import router as model_hub_router
from app.model_hub.service import ModelReferenceRegistry, create_model_hub_runtime_state
from app.resolvers import register_all_resolvers
from app.runtime.deps import install_api_runtime, shutdown_api_runtime
from app.runtime.router import router as runtime_router
from app.toolhub.references import ToolhubReferenceRegistry
from app.toolhub.router import router as toolhub_router
from app.toolhub.service import ToolhubDeps, close_toolhub_service, install_toolhub_service
from worker.celery_app import create_celery_app

logger = logging.getLogger(__name__)

ReadinessCheckFn = Callable[[], Awaitable[dict[str, Any]]]


class _DynamicCORSMiddleware:
    """在未显式传入 settings 时，待 lifespan 完成配置加载后延迟装配 CORSMiddleware。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._cors: CORSMiddleware | None = None
        self._resolved = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self._resolved:
            asgi_app = scope.get("app")
            state_settings = getattr(getattr(asgi_app, "state", None), "settings", None)
            if isinstance(state_settings, Settings):
                self._cors = CORSMiddleware(
                    self.app,
                    allow_origins=state_settings.cors_origin_list(),
                    allow_credentials=True,
                    allow_methods=["*"],
                    allow_headers=["*"],
                    expose_headers=["X-Request-ID", "ETag"],
                )
                self._resolved = True
        if self._cors is not None:
            await self._cors(scope, receive, send)
            return
        await self.app(scope, receive, send)


class _DynamicCSRFMiddleware:
    """未显式传入 settings 时，待 lifespan 加载配置后按 CORS 允许列表装配 CSRF 校验。

    配置就绪前的写请求照样校验（只认同源来源与 X-Requested-With），不会放行。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._fallback = CSRFMiddleware(app, allowed_origins=())
        self._csrf: CSRFMiddleware | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._csrf is None:
            asgi_app = scope.get("app")
            state_settings = getattr(getattr(asgi_app, "state", None), "settings", None)
            if isinstance(state_settings, Settings):
                self._csrf = CSRFMiddleware(
                    self.app, allowed_origins=state_settings.cors_origin_list()
                )
        await (self._csrf or self._fallback)(scope, receive, send)


class HealthResponse(BaseModel):
    """基础存活/健康检查响应。"""

    status: str
    service: str
    version: str


class ReadinessResponse(BaseModel):
    """全依赖深度就绪检查响应。"""

    status: str
    service: str
    checks: dict[str, dict[str, Any]]


def create_app(
    *,
    settings: Settings | None = None,
    validate_settings_on_startup: bool = True,
    readiness_checks: dict[str, ReadinessCheckFn] | None = None,
) -> FastAPI:
    """构造带完整工程底座与生命周期管理的 FastAPI 应用实例。"""
    initial_telemetry: TelemetryManager | None = (
        TelemetryManager(settings) if settings is not None else None
    )

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        db_manager: DatabaseManager | None = None
        redis_manager: RedisManager | None = None
        telemetry: TelemetryManager | None = initial_telemetry
        http_client_pool = HttpClientPool()
        task_registry = BackgroundTaskRegistry()
        listener_task: asyncio.Task[None] | None = None
        app_instance.state.tasks = task_registry
        app_instance.state.http_client_pool = http_client_pool

        if validate_settings_on_startup:
            active = settings if settings is not None else get_settings()
            app_instance.state.settings = active

            known_secrets = active.log_redaction_secrets()
            configure_logging(
                active.log_level,
                json_output=active.log_json_output(),
                known_secrets=known_secrets,
            )

            if telemetry is None:
                telemetry = TelemetryManager(active)
            telemetry.setup()
            app_instance.state.telemetry = telemetry

            cipher = EnvelopeCipher(
                active_version=active.encryption_master_key_version,
                key_ring=active.master_key_ring(),
            )
            app_instance.state.cipher = cipher
            db_manager = DatabaseManager(active)
            redis_manager = RedisManager(active)
            storage_client = S3StorageClient(active)

            app_instance.state.db = db_manager
            app_instance.state.redis = redis_manager
            app_instance.state.storage = storage_client
            # jieba 首次加载词典约 1 秒；在线程里预热，免得第一个检索请求阻塞事件循环
            await anyio.to_thread.run_sync(ANALYZER.warm_up)
            app_instance.state.task_queue = CeleryTaskQueue(
                create_celery_app(
                    broker_url=active.resolved_celery_broker_url(),
                    result_backend=active.resolved_celery_result_backend(),
                )
            )
            app_instance.state.iam_store_factory = SqlAlchemyIamStore
            app_instance.state.iam_sessions = RedisSessionStore.from_settings(
                redis_manager.client, active
            )

            key_pool, self_hosted_mgr, oauth_cache, catalog_cache = create_model_hub_runtime_state(
                redis_mgr=redis_manager,
                cipher=cipher,
            )
            app_instance.state.model_key_pool = key_pool
            app_instance.state.model_self_hosted = self_hosted_mgr
            app_instance.state.model_oauth_cache = oauth_cache
            app_instance.state.model_catalog_cache = catalog_cache
            listener_task = asyncio.create_task(
                catalog_cache.run_invalidation_listener(redis_manager.client),
                name="model-catalog-invalidation-listener",
            )
            install_toolhub_service(
                app_instance.state,
                ToolhubDeps(
                    settings=active,
                    session_factory=db_manager.session_factory,
                    cipher=cipher,
                    grant_store_factory=SqlAlchemyIamStore,
                    redis_mgr=redis_manager,
                    telemetry=telemetry,
                    storage=storage_client,
                ),
            )
            # 运行时用到上面的数据库、Redis、任务队列、模型中心、toolhub 和 IAM；
            # 没装配时运行接口返回 503
            install_api_runtime(app_instance.state)

            if readiness_checks is None:
                app_instance.state.readiness_checks = {
                    "postgres": db_manager.check_health,
                    "redis": redis_manager.check_health,
                    "storage": storage_client.check_health,
                }
            else:
                app_instance.state.readiness_checks = dict(readiness_checks)
        else:
            key_pool, self_hosted_mgr, oauth_cache, catalog_cache = create_model_hub_runtime_state()
            app_instance.state.model_key_pool = key_pool
            app_instance.state.model_self_hosted = self_hosted_mgr
            app_instance.state.model_oauth_cache = oauth_cache
            app_instance.state.model_catalog_cache = catalog_cache
            app_instance.state.telemetry = telemetry
            app_instance.state.readiness_checks = (
                dict(readiness_checks) if readiness_checks is not None else {}
            )

        try:
            yield
        finally:
            if listener_task is not None:
                listener_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await listener_task
            await task_registry.drain(timeout_seconds=15.0)
            # 排空后还没结束的运行标为中断；要在关闭 Redis 和数据库之前
            await shutdown_api_runtime(app_instance.state)
            await close_toolhub_service(app_instance.state)
            await http_client_pool.aclose()
            if redis_manager is not None:
                await redis_manager.aclose()
            if db_manager is not None:
                await db_manager.dispose()
            if telemetry is not None:
                telemetry.shutdown()

    application = FastAPI(
        title="Enterprise Agent Platform API",
        version=settings.app_version if settings is not None else "0.1.0",
        description="企业智能体平台后端服务（后台 / 前台 / 开放接口）",
        lifespan=lifespan,
    )
    # 资源模块（知识库、智能体……）启动时往这里登记解析器，资源授权接口据此找资源
    application.state.iam_resources = ResourceRegistry()
    register_all_resolvers(application.state.iam_resources)
    # 上层模块登记它们对模型、路由、向量空间的引用：模型中心删除前查，用量分组取名称
    application.state.model_references = ModelReferenceRegistry()
    register_model_references(application.state.model_references)
    register_agent_model_references(application.state.model_references)
    # 智能体登记它对工具绑定、HTTP 凭据的引用：toolhub 删除前查
    application.state.toolhub_references = ToolhubReferenceRegistry()
    register_agent_toolhub_references(application.state.toolhub_references)

    # add_middleware 后加的在外层：运行顺序为 RequestContext → CORS → CSRF → 路由，
    # CSRF 的 403 因此带得上 CORS 头和 request_id
    if settings is not None:
        application.add_middleware(CSRFMiddleware, allowed_origins=settings.cors_origin_list())
        application.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list(),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-Request-ID", "ETag"],
        )
    else:
        application.add_middleware(_DynamicCSRFMiddleware)
        if validate_settings_on_startup:
            application.add_middleware(_DynamicCORSMiddleware)

    application.add_middleware(RequestContextMiddleware, telemetry=initial_telemetry)
    register_error_handlers(application)
    application.include_router(iam_router)
    application.include_router(model_hub_router)
    application.include_router(knowledge_router)
    application.include_router(agent_router)
    application.include_router(runtime_router)
    application.include_router(toolhub_router)

    @application.get("/livez", response_model=HealthResponse, tags=["system"])
    async def livez() -> HealthResponse:
        return HealthResponse(
            status="alive",
            service="agent-platform-backend",
            version=application.version,
        )

    @application.get("/healthz", response_model=HealthResponse, tags=["system"])
    async def healthz() -> HealthResponse:
        return HealthResponse(
            status="ok",
            service="agent-platform-backend",
            version=application.version,
        )

    @application.get(
        "/readyz",
        response_model=ReadinessResponse,
        responses={503: {"model": ReadinessResponse}},
        tags=["system"],
    )
    async def readyz() -> Response:
        checks: dict[str, ReadinessCheckFn] = getattr(application.state, "readiness_checks", {})
        results: dict[str, dict[str, Any]] = {}
        all_ok = True

        for name, check_fn in checks.items():
            try:
                results[name] = await check_fn()
            except Exception:
                # 异常文本可能带连接串里的主机、端口和用户名：只进日志，不进响应
                all_ok = False
                logger.warning("就绪检查失败：%s", name, exc_info=True)
                results[name] = {"status": "error"}

        payload = ReadinessResponse(
            status="ready" if all_ok else "not_ready",
            service="agent-platform-backend",
            checks=results,
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK if all_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(),
        )

    @application.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        active_settings: Settings | None = getattr(application.state, "settings", settings)
        if active_settings is not None and not active_settings.metrics_enabled:
            return Response(status_code=status.HTTP_404_NOT_FOUND)
        telemetry_mgr: TelemetryManager | None = getattr(
            application.state, "telemetry", initial_telemetry
        )
        if telemetry_mgr is None:
            return Response(content=b"", media_type="text/plain")
        body, content_type = await telemetry_mgr.scrape()
        return Response(content=body, media_type=content_type)

    return application


app = create_app()
