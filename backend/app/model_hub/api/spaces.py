"""向量空间的引用列表（docs/design/model-hub-v2.md 第 6.7 节）。

空间不可修改，这一轮也不做删除；建时探测维度改在已有的 POST /embedding-spaces 上。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.model_hub.api.deps import ServiceDep, manage_guard
from app.model_hub.schemas.manage import ReferencesOut

router = APIRouter(prefix="/embedding-spaces")


@router.get(
    "/{space_id}/references", response_model=ReferencesOut, dependencies=[Depends(manage_guard)]
)
async def space_references_endpoint(space_id: int, service: ServiceDep) -> ReferencesOut:
    """哪些知识库在用（当前空间、迁移中的新旧空间）；引用列表含库名，要 model.manage。"""
    return await service.management.space_references(space_id)
