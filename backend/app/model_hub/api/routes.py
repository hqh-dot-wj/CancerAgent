"""路由的详情、修改、启停、删除、引用与测试（docs/design/model-hub-v2.md 第 6.6 节）。

详情要 model.read；写操作、引用列表与测试（会产生费用）要 model.manage。别名、类别不能改。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, status

from app.model_hub.api.deps import ManagerDep, ServiceDep, actor_of, manage_guard, read_guard
from app.model_hub.schemas import ModelRouteOut
from app.model_hub.schemas.manage import ReferencesOut, RouteTestOut, RouteUpdateIn

router = APIRouter(prefix="/routes")


@router.get("/{route_id}", response_model=ModelRouteOut, dependencies=[Depends(read_guard)])
async def get_route_endpoint(route_id: str, service: ServiceDep) -> ModelRouteOut:
    return await service.management.route_detail(route_id)


@router.patch("/{route_id}", response_model=ModelRouteOut, dependencies=[Depends(manage_guard)])
async def update_route_endpoint(
    route_id: str, payload: RouteUpdateIn, service: ServiceDep, admin: ManagerDep
) -> ModelRouteOut:
    return await service.management.update_route(route_id, payload, actor=actor_of(admin))


@router.post(
    "/{route_id}/disable", response_model=ModelRouteOut, dependencies=[Depends(manage_guard)]
)
async def disable_route_endpoint(
    route_id: str, service: ServiceDep, admin: ManagerDep
) -> ModelRouteOut:
    return await service.management.set_route_enabled(
        route_id, enabled=False, actor=actor_of(admin)
    )


@router.post(
    "/{route_id}/enable", response_model=ModelRouteOut, dependencies=[Depends(manage_guard)]
)
async def enable_route_endpoint(
    route_id: str, service: ServiceDep, admin: ManagerDep
) -> ModelRouteOut:
    return await service.management.set_route_enabled(route_id, enabled=True, actor=actor_of(admin))


@router.delete(
    "/{route_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    dependencies=[Depends(manage_guard)],
)
async def delete_route_endpoint(route_id: str, service: ServiceDep, admin: ManagerDep) -> None:
    """被知识库设置或配置默认路由引用时 409。"""
    await service.management.delete_route(route_id, actor=actor_of(admin))


@router.get(
    "/{route_id}/references", response_model=ReferencesOut, dependencies=[Depends(manage_guard)]
)
async def route_references_endpoint(route_id: str, service: ServiceDep) -> ReferencesOut:
    return await service.management.route_references(route_id)


@router.post("/{route_id}/test", response_model=RouteTestOut, dependencies=[Depends(manage_guard)])
async def test_route_endpoint(
    route_id: str, service: ServiceDep, admin: ManagerDep
) -> RouteTestOut:
    """走完整规划（允许备用）发一次最小探针，返回实际落到的模型。"""
    return await service.management.test_route(route_id, actor=actor_of(admin))
