"""model_hub 后台管理 REST 路由（只做参数解析与依赖装配，业务逻辑委托给 ModelHubService）。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status

from app.core.crypto import EnvelopeCipher
from app.core.database import DatabaseManager
from app.core.errors import AppError
from app.core.redis import RedisManager
from app.core.storage import S3StorageClient
from app.core.telemetry import TelemetryManager
from app.iam.deps import require_permission
from app.iam.principal import Principal
from app.model_hub.domain import ModelCategory
from app.model_hub.schemas import (
    ConnectivityTestOut,
    CredentialCreateIn,
    CredentialOut,
    EmbeddingSpaceCreateIn,
    EmbeddingSpaceOut,
    EndpointCreateIn,
    EndpointOut,
    ModelCreateIn,
    ModelOut,
    ModelRouteCreateIn,
    ModelRouteOut,
    ProviderCreateIn,
    ProviderOut,
    ProviderPresetOut,
)
from app.model_hub.service import ModelHubService, build_db_model_hub_service

router = APIRouter(prefix="/api/admin/v1/model-hub", tags=["admin-model-hub"])

# 读模型、路由、向量空间、预设要「查看模型」；供应商列表含凭据前缀和内网推理节点地址，
# 连通性测试会用真实密钥调用模型、产生费用，二者与全部写操作一样要「管理模型」
read_guard = require_permission("model.read")
manage_guard = require_permission("model.manage")


async def get_model_hub_service(request: Request) -> AsyncIterator[ModelHubService]:
    """从 FastAPI app.state 装配事务级 ModelHubService（测试可通过 dependency_overrides 替换）。"""
    db: DatabaseManager | None = getattr(request.app.state, "db", None)
    cipher: EnvelopeCipher | None = getattr(request.app.state, "cipher", None)
    if db is None or cipher is None:
        raise AppError(
            status_code=503,
            code="MODEL_HUB_UNINITIALIZED",
            title="模型中心服务尚未完成初始化",
            detail="数据库会话工厂或信封加密器未就绪",
        )

    redis_mgr: RedisManager | None = getattr(request.app.state, "redis", None)
    storage: S3StorageClient | None = getattr(request.app.state, "storage", None)
    telemetry: TelemetryManager | None = getattr(request.app.state, "telemetry", None)
    key_pool = getattr(request.app.state, "model_key_pool", None)
    self_hosted = getattr(request.app.state, "model_self_hosted", None)
    oauth_cache = getattr(request.app.state, "model_oauth_cache", None)
    catalog_cache = getattr(request.app.state, "model_catalog_cache", None)
    http_client_pool = getattr(request.app.state, "http_client_pool", None)
    active_settings = getattr(request.app.state, "settings", None)
    allowed_cidrs = active_settings.self_hosted_cidr_list() if active_settings is not None else None
    require_explicit_cidr = bool(active_settings is not None and active_settings.app_env == "prod")

    async with db.session_factory() as db_session:
        try:
            yield build_db_model_hub_service(
                db_session=db_session,
                cipher=cipher,
                session_factory=db.session_factory,
                redis_mgr=redis_mgr,
                storage=storage,
                telemetry=telemetry,
                key_pool=key_pool,
                self_hosted=self_hosted,
                oauth_cache=oauth_cache,
                catalog_cache=catalog_cache,
                http_client_pool=http_client_pool,
                allowed_cidrs=allowed_cidrs,
                require_explicit_cidr=require_explicit_cidr,
            )
            await db_session.commit()
        except Exception:
            await db_session.rollback()
            raise


ServiceDep = Annotated[ModelHubService, Depends(get_model_hub_service)]
# 写接口在装饰器里也挂 manage_guard：装饰器依赖最先执行，未授权的请求不会先开数据库会话；
# 参数里的同一个依赖直接复用这次结果
ManagerDep = Annotated[Principal, Depends(manage_guard)]


@router.get("/presets", response_model=list[ProviderPresetOut], dependencies=[Depends(read_guard)])
async def list_presets_endpoint(service: ServiceDep) -> list[ProviderPresetOut]:
    """查询平台内置的 6 大主流云厂商与 4 类自建集群快速接入预设。"""
    return service.list_provider_presets()


@router.post(
    "/providers",
    response_model=ProviderOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(manage_guard)],
)
async def create_provider_endpoint(
    payload: ProviderCreateIn,
    service: ServiceDep,
    admin: ManagerDep,
) -> ProviderOut:
    """新增模型供应商或自建推理集群入口（密钥自动信封加密，响应仅返回脱敏前缀）。"""
    return await service.create_provider(
        payload,
        actor_id=admin.user_id,
        client_ip=admin.client_ip,
    )


@router.get("/providers", response_model=list[ProviderOut], dependencies=[Depends(manage_guard)])
async def list_providers_endpoint(service: ServiceDep) -> list[ProviderOut]:
    """查询全部已配置的模型供应商、多 Key 池状态与自建推理节点。"""
    return await service.list_providers()


@router.post(
    "/providers/{provider_id}/credentials",
    response_model=CredentialOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(manage_guard)],
)
async def add_credential_endpoint(
    provider_id: str,
    payload: CredentialCreateIn,
    service: ServiceDep,
    admin: ManagerDep,
) -> CredentialOut:
    """为供应商追加备用/轮询 API Key 凭证。"""
    return await service.add_credential(
        provider_id,
        payload,
        actor_id=admin.user_id,
        client_ip=admin.client_ip,
    )


@router.post(
    "/providers/{provider_id}/endpoints",
    response_model=EndpointOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(manage_guard)],
)
async def add_provider_endpoint(
    provider_id: str,
    payload: EndpointCreateIn,
    service: ServiceDep,
    admin: ManagerDep,
) -> EndpointOut:
    """为自建推理集群追加多实例负载均衡与并发控制节点。"""
    return await service.add_endpoint(
        provider_id,
        payload,
        actor_id=admin.user_id,
        client_ip=admin.client_ip,
    )


@router.post(
    "/models",
    response_model=ModelOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(manage_guard)],
)
async def create_model_endpoint(
    payload: ModelCreateIn,
    service: ServiceDep,
    admin: ManagerDep,
) -> ModelOut:
    """注册物理模型（三维分类：category + capabilities + tier）。"""
    return await service.create_model(
        payload,
        actor_id=admin.user_id,
        client_ip=admin.client_ip,
    )


@router.get("/models", response_model=list[ModelOut], dependencies=[Depends(read_guard)])
async def list_models_endpoint(
    service: ServiceDep,
    category: Annotated[ModelCategory | None, Query()] = None,
) -> list[ModelOut]:
    """查询已注册的模型列表，支持按模型类别过滤。"""
    return await service.list_models(category=category)


@router.post(
    "/models/{model_id}/test",
    response_model=ConnectivityTestOut,
    dependencies=[Depends(manage_guard)],
)
async def test_model_connectivity_endpoint(
    model_id: str,
    service: ServiceDep,
) -> ConnectivityTestOut:
    """向指定模型发送真实最小探针请求，检验密钥、网络代理与协议连通性。"""
    return await service.test_model_connectivity(model_id)


@router.post(
    "/embedding-spaces",
    response_model=EmbeddingSpaceOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(manage_guard)],
)
async def create_embedding_space_endpoint(
    payload: EmbeddingSpaceCreateIn,
    service: ServiceDep,
    admin: ManagerDep,
) -> EmbeddingSpaceOut:
    """创建不可变向量空间（锁定知识库向量模型与维度）。"""
    return await service.create_embedding_space(
        payload,
        actor_id=admin.user_id,
        client_ip=admin.client_ip,
    )


@router.get(
    "/embedding-spaces",
    response_model=list[EmbeddingSpaceOut],
    dependencies=[Depends(read_guard)],
)
async def list_embedding_spaces_endpoint(service: ServiceDep) -> list[EmbeddingSpaceOut]:
    """查询全部向量空间配置。"""
    return await service.list_embedding_spaces()


@router.post(
    "/routes",
    response_model=ModelRouteOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(manage_guard)],
)
async def create_route_endpoint(
    payload: ModelRouteCreateIn,
    service: ServiceDep,
    admin: ManagerDep,
) -> ModelRouteOut:
    """创建逻辑模型路由组（如 @default/chat），绑定主模型、经济模型、容灾降级链与数据驻留边界。"""
    return await service.create_route(
        payload,
        actor_id=admin.user_id,
        client_ip=admin.client_ip,
    )


@router.get("/routes", response_model=list[ModelRouteOut], dependencies=[Depends(read_guard)])
async def list_routes_endpoint(service: ServiceDep) -> list[ModelRouteOut]:
    """查询全部逻辑模型路由别名组。"""
    return await service.list_routes()
