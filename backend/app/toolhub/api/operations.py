"""操作的接口：可调用的操作、全部操作、复核与开关（docs/design/toolhub-v1.md 第 3.5、3.6、9.2 节）。

路径相对 /api/admin/v1，实现在 admin/review.py。
操作名可以含「.」，路径参数 name 原样是 MCP 的 tool name。复核和改开关不带 If-Match：
tool_operation 没有 version 列，复核靠 definition_hash 防并发（409 OPERATION_CHANGED）。
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Depends

from app.toolhub.admin import review
from app.toolhub.admin.context import AdminContextDep
from app.toolhub.api.deps import OperationsReader, ToolManager, manage_guard, problem
from app.toolhub.schemas import (
    CatalogOperationOut,
    OperationApproveIn,
    OperationDetailOut,
    OperationUpdateIn,
    ToolOperationOut,
)

TOOL_PATH = "/tools/{tool_id}"
OPERATION_PATH = "/tools/{tool_id}/operations/{name}"

router = APIRouter()

_TOOL_NOT_FOUND = problem(HTTPStatus.NOT_FOUND, "TOOL_NOT_FOUND")
_NOT_FOUND = problem(HTTPStatus.NOT_FOUND, "TOOL_NOT_FOUND", "TOOL_OPERATION_NOT_FOUND")


@router.get(
    f"{TOOL_PATH}/operations", response_model=list[ToolOperationOut], responses=_TOOL_NOT_FOUND
)
async def list_operations_endpoint(
    tool_id: str, *, principal: OperationsReader, ctx: AdminContextDep
) -> list[ToolOperationOut]:
    """可调用的操作（2.7 的前两条），按服务返回的顺序；字段取自复核过的定义。"""
    return await review.list_callable_operations(ctx, tool_id)


@router.get(
    f"{TOOL_PATH}/catalog",
    response_model=list[CatalogOperationOut],
    dependencies=[Depends(manage_guard)],
    responses=_TOOL_NOT_FOUND,
)
async def list_catalog_endpoint(
    tool_id: str, *, principal: ToolManager, ctx: AdminContextDep
) -> list[CatalogOperationOut]:
    """全部操作，含待复核、已移除、已停用的，按服务返回的顺序；字段取自当前定义。"""
    return await review.list_catalog(ctx, tool_id)


@router.get(
    OPERATION_PATH,
    response_model=OperationDetailOut,
    dependencies=[Depends(manage_guard)],
    responses=_NOT_FOUND,
)
async def get_operation_endpoint(
    tool_id: str, name: str, *, principal: ToolManager, ctx: AdminContextDep
) -> OperationDetailOut:
    """当前定义和已复核定义，复核时对比用。"""
    return await review.get_operation_detail(ctx, tool_id, name)


@router.patch(
    OPERATION_PATH,
    response_model=CatalogOperationOut,
    dependencies=[Depends(manage_guard)],
    responses=_NOT_FOUND | problem(HTTPStatus.CONFLICT, "TOOL_TYPE_MISMATCH"),
)
async def update_operation_endpoint(
    tool_id: str,
    name: str,
    data: OperationUpdateIn,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
) -> CatalogOperationOut:
    """改副作用标记或启停，记审计；改了副作用以后 side_effect_source 变成 admin。
    函数工具的操作随发布生效，从仓库装的随版本生效，不在这里改（409 TOOL_TYPE_MISMATCH）。"""
    return await review.update_operation(ctx, tool_id, name, data)


@router.post(
    f"{OPERATION_PATH}/approve",
    response_model=CatalogOperationOut,
    dependencies=[Depends(manage_guard)],
    responses=_NOT_FOUND | problem(HTTPStatus.CONFLICT, "OPERATION_CHANGED", "TOOL_TYPE_MISMATCH"),
)
async def approve_operation_endpoint(
    tool_id: str,
    name: str,
    data: OperationApproveIn,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
) -> CatalogOperationOut:
    """definition_hash 必须等于当前的 current_hash；通过后已复核定义换成当前定义（3.5）。
    函数工具的操作发布时就已复核，从仓库装的安装、换版本时就已复核，不在这里复核（409
    TOOL_TYPE_MISMATCH）。"""
    return await review.approve_operation(ctx, tool_id, name, data)
