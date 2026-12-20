"""资源授权接口（设计 5.5）：/api/admin/v1/iam/resources/{resource_type}/{resource_id}/...

守卫 require_path_resource 从路径取资源类型和 id：类型未注册、资源不存在或对他一个动作也没有
→ 404（不暴露资源是否存在），缺 grant / transfer → 403。
守卫自己从 request.path_params 取值，路由函数仍声明这两个路径参数，OpenAPI 才会列出它们。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.iam.deps import AuditSinkDep, IamStoreDep, PrincipalDep
from app.iam.grant_service import (
    GrantContext,
    list_grants,
    remove_grant,
    set_grant,
    transfer_resource,
)
from app.iam.permissions import Subject, SubjectType
from app.iam.resource_deps import AuthorizedResource, require_path_resource, resource_not_found
from app.iam.resources import BoundResourcesDep
from app.iam.schemas.grants import GrantIn, GrantListOut, GrantOut, TransferIn

router = APIRouter(prefix="/api/admin/v1/iam", tags=["admin-iam-grants"])

GRANTS_PATH = "/resources/{resource_type}/{resource_id}/grants"
GRANT_ROW_PATH = "/resources/{resource_type}/{resource_id}/grants/{subject_type}/{subject_id}"
TRANSFER_PATH = "/resources/{resource_type}/{resource_id}/transfer"

grant_guard = require_path_resource("resource_type", "resource_id", "grant")
transfer_guard = require_path_resource("resource_type", "resource_id", "transfer")

GrantableDep = Annotated[AuthorizedResource, Depends(grant_guard)]
TransferableDep = Annotated[AuthorizedResource, Depends(transfer_guard)]


async def grant_context(
    request: Request, *, principal: PrincipalDep, store: IamStoreDep, audit: AuditSinkDep
) -> GrantContext:
    """与守卫共用同一请求内缓存的登录人、存储和审计（同一个数据库会话）。"""
    return GrantContext(request=request, principal=principal, store=store, audit=audit)


GrantContextDep = Annotated[GrantContext, Depends(grant_context)]


@router.get(GRANTS_PATH, response_model=GrantListOut)
async def list_resource_grants(
    resource_type: str,
    resource_id: str,
    *,
    resource: GrantableDep,
    ctx: GrantContextDep,
) -> GrantListOut:
    """资源的授权列表，以及当前登录人在它上面能做什么、能授哪些级别。"""
    return await list_grants(ctx, resource)


@router.put(GRANTS_PATH, response_model=GrantOut)
async def set_resource_grant(
    resource_type: str,
    resource_id: str,
    body: GrantIn,
    *,
    resource: GrantableDep,
    ctx: GrantContextDep,
) -> GrantOut:
    """新增或修改一个主体的授权级别。"""
    return await set_grant(ctx, resource, body)


@router.delete(GRANT_ROW_PATH, status_code=HTTPStatus.NO_CONTENT)
async def remove_resource_grant(
    resource_type: str,
    resource_id: str,
    subject_type: SubjectType,
    subject_id: str,
    *,
    resource: GrantableDep,
    ctx: GrantContextDep,
) -> None:
    """删除一个主体的授权。全员的 subject_id 是 '*'。"""
    await remove_grant(ctx, resource, Subject(subject_type, subject_id))


@router.post(TRANSFER_PATH, status_code=HTTPStatus.NO_CONTENT)
async def transfer_resource_owner(
    resource_type: str,
    resource_id: str,
    body: TransferIn,
    *,
    resource: TransferableDep,
    ctx: GrantContextDep,
    resources: BoundResourcesDep,
) -> None:
    """把资源转给另一个启用中的用户；原所有者保留「管理」级授权。"""
    resolver = resources.resolver(resource.ref.resource_type)
    if resolver is None:
        # 守卫刚按同一份注册表找到过资源，走到这里说明接线有误：仍按资源不存在拒绝
        raise resource_not_found()
    await transfer_resource(ctx, resource, resolver, body.new_owner_id)
