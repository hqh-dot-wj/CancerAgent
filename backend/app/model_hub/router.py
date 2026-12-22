"""model_hub 后台管理 REST 路由（只做参数解析与依赖装配，业务逻辑委托给 ModelHubService）。

v1 的新建与列表接口在这里；v2 的修改、启停、删除、引用、测试与用量接口在 api/ 子路由，
由这里汇总（docs/design/model-hub-v2.md 第 8.1 节）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.iam.deps import DbSessionDep
from app.model_hub.api import SUBROUTERS
from app.model_hub.api.deps import (
    ListAccessDep,
    ManagerDep,
    ServiceDep,
    list_guard,
    manage_guard,
    provide_model_hub_service,
    read_guard,
)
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
from app.model_hub.schemas.usable import UsableModelOut, UsableRouteOut
from app.model_hub.usable import list_usable_models, list_usable_routes

__all__ = ["get_model_hub_service", "manage_guard", "read_guard", "router"]

router = APIRouter(prefix="/api/admin/v1/model-hub", tags=["admin-model-hub"])

# 依赖函数已搬到 api/deps.py；保留原名，测试的 dependency_overrides 照旧可用
get_model_hub_service = provide_model_hub_service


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


@router.get(
    "/models",
    response_model=list[ModelOut] | list[UsableModelOut],
    dependencies=[Depends(list_guard)],
)
async def list_models_endpoint(
    service: ServiceDep,
    access: ListAccessDep,
    session: DbSessionDep,
    category: Annotated[ModelCategory | None, Query()] = None,
) -> list[ModelOut] | list[UsableModelOut]:
    """查询已注册的模型列表，支持按模型类别过滤。

    action=use 只要求登录，只列自己能用的，每项是 UsableModelOut（不含供应商和凭据）。
    """
    if access.action is None:
        return await service.list_models(category=category)
    return await list_usable_models(session, access.use_scope(), category=category)


@router.post(
    "/models/{model_id}/test",
    response_model=ConnectivityTestOut,
    dependencies=[Depends(manage_guard)],
)
async def test_model_connectivity_endpoint(
    model_id: str,
    service: ServiceDep,
    admin: ManagerDep,
) -> ConnectivityTestOut:
    """向指定模型发送真实最小探针请求，检验密钥、网络代理与协议连通性。会产生费用，记审计。"""
    return await service.test_model_connectivity(
        model_id, actor_id=admin.user_id, client_ip=admin.client_ip
    )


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


@router.get(
    "/routes",
    response_model=list[ModelRouteOut] | list[UsableRouteOut],
    dependencies=[Depends(list_guard)],
)
async def list_routes_endpoint(
    service: ServiceDep, access: ListAccessDep, session: DbSessionDep
) -> list[ModelRouteOut] | list[UsableRouteOut]:
    """查询全部逻辑模型路由别名组。

    action=use 只要求登录，只列自己能用的，每项是 UsableRouteOut（类别、能力取主模型的）。
    """
    if access.action is None:
        return await service.list_routes()
    return await list_usable_routes(session, access.use_scope())


for _subrouter in SUBROUTERS:
    router.include_router(_subrouter)
