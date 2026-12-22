"""模型的详情、修改、启停、删除与引用（docs/design/model-hub-v2.md 第 6.5 节）。

详情要 model.read（和模型列表同级）；写操作与引用列表（含知识库名）要 model.manage。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, status

from app.model_hub.api.deps import ManagerDep, ServiceDep, actor_of, manage_guard, read_guard
from app.model_hub.schemas import ModelOut
from app.model_hub.schemas.manage import ModelUpdateIn, ReferencesOut

router = APIRouter(prefix="/models")


@router.get("/{model_id}", response_model=ModelOut, dependencies=[Depends(read_guard)])
async def get_model_endpoint(model_id: str, service: ServiceDep) -> ModelOut:
    return await service.management.model_detail(model_id)


@router.patch("/{model_id}", response_model=ModelOut, dependencies=[Depends(manage_guard)])
async def update_model_endpoint(
    model_id: str, payload: ModelUpdateIn, service: ServiceDep, admin: ManagerDep
) -> ModelOut:
    """被向量空间引用的模型不能改 dims（409 MODEL_HUB_FIELD_LOCKED）；单价只影响之后的调用。"""
    return await service.management.update_model(model_id, payload, actor=actor_of(admin))


@router.post("/{model_id}/disable", response_model=ModelOut, dependencies=[Depends(manage_guard)])
async def disable_model_endpoint(model_id: str, service: ServiceDep, admin: ManagerDep) -> ModelOut:
    return await service.management.set_model_enabled(
        model_id, enabled=False, actor=actor_of(admin)
    )


@router.post("/{model_id}/enable", response_model=ModelOut, dependencies=[Depends(manage_guard)])
async def enable_model_endpoint(model_id: str, service: ServiceDep, admin: ManagerDep) -> ModelOut:
    return await service.management.set_model_enabled(model_id, enabled=True, actor=actor_of(admin))


@router.delete(
    "/{model_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    dependencies=[Depends(manage_guard)],
)
async def delete_model_endpoint(model_id: str, service: ServiceDep, admin: ManagerDep) -> None:
    """有引用（路由、向量空间、升级关系、知识库、配置默认路由）时 409。"""
    await service.management.delete_model(model_id, actor=actor_of(admin))


@router.get(
    "/{model_id}/references", response_model=ReferencesOut, dependencies=[Depends(manage_guard)]
)
async def model_references_endpoint(model_id: str, service: ServiceDep) -> ReferencesOut:
    return await service.management.model_references(model_id)
