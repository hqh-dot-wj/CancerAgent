"""角色、权限目录与角色绑定接口（设计 5.4）。

每个接口都直接挂功能权限守卫：查看 iam.role.read，增删改 iam.role.manage，分配 iam.role.assign。
防提权、超级管理员、账号层级等规则在 app.iam.role_service。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request

from app.core.audit import AuditSink
from app.iam import role_service
from app.iam.deps import AuditSinkDep, IamStoreDep, require_permission
from app.iam.ports import IamStore
from app.iam.principal import Principal
from app.iam.role_service import RoleContext
from app.iam.schemas.roles import (
    ID_MAX_LENGTH,
    BindingIn,
    BindingOut,
    BindingSubjectType,
    PermissionOut,
    RoleCreateIn,
    RoleOut,
    RoleUpdateIn,
    UserRolesIn,
    UserRolesOut,
)

router = APIRouter(prefix="/api/admin/v1/iam", tags=["admin-iam-roles"])

read_guard = require_permission("iam.role.read")
manage_guard = require_permission("iam.role.manage")
assign_guard = require_permission("iam.role.assign")

ManagerDep = Annotated[Principal, Depends(manage_guard)]
AssignerDep = Annotated[Principal, Depends(assign_guard)]
RoleIdPath = Annotated[str, Path(max_length=ID_MAX_LENGTH)]
UserIdPath = Annotated[str, Path(max_length=ID_MAX_LENGTH)]
SubjectIdPath = Annotated[str, Path(max_length=ID_MAX_LENGTH)]


def _context(
    request: Request, principal: Principal, store: IamStore, audit: AuditSink
) -> RoleContext:
    return RoleContext(store=store, audit=audit, principal=principal, request=request)


@router.get("/permissions", response_model=list[PermissionOut], dependencies=[Depends(read_guard)])
async def list_permissions() -> list[PermissionOut]:
    """权限码目录，按目录顺序。"""
    return PermissionOut.catalog()


@router.get("/roles", response_model=list[RoleOut], dependencies=[Depends(read_guard)])
async def list_roles(store: IamStoreDep) -> list[RoleOut]:
    return await role_service.list_roles(store)


@router.post("/roles", status_code=HTTPStatus.CREATED, response_model=RoleOut)
async def create_role(
    body: RoleCreateIn,
    *,
    request: Request,
    principal: ManagerDep,
    store: IamStoreDep,
    audit: AuditSinkDep,
) -> RoleOut:
    return await role_service.create_role(_context(request, principal, store, audit), body)


@router.patch("/roles/{role_id}", response_model=RoleOut)
async def update_role(
    role_id: RoleIdPath,
    body: RoleUpdateIn,
    *,
    request: Request,
    principal: ManagerDep,
    store: IamStoreDep,
    audit: AuditSinkDep,
) -> RoleOut:
    ctx = _context(request, principal, store, audit)
    return await role_service.update_role(ctx, role_id, body)


@router.delete("/roles/{role_id}", status_code=HTTPStatus.NO_CONTENT)
async def delete_role(
    role_id: RoleIdPath,
    *,
    request: Request,
    principal: ManagerDep,
    store: IamStoreDep,
    audit: AuditSinkDep,
) -> None:
    await role_service.delete_role(_context(request, principal, store, audit), role_id)


@router.get(
    "/roles/{role_id}/bindings",
    response_model=list[BindingOut],
    dependencies=[Depends(read_guard)],
)
async def list_role_bindings(role_id: RoleIdPath, store: IamStoreDep) -> list[BindingOut]:
    return await role_service.list_role_bindings(store, role_id)


@router.post("/roles/{role_id}/bindings", status_code=HTTPStatus.NO_CONTENT)
async def add_role_binding(
    role_id: RoleIdPath,
    body: BindingIn,
    *,
    request: Request,
    principal: AssignerDep,
    store: IamStoreDep,
    audit: AuditSinkDep,
) -> None:
    ctx = _context(request, principal, store, audit)
    await role_service.add_role_binding(ctx, role_id, body.to_subject())


@router.delete(
    "/roles/{role_id}/bindings/{subject_type}/{subject_id}", status_code=HTTPStatus.NO_CONTENT
)
async def remove_role_binding(
    role_id: RoleIdPath,
    subject_type: BindingSubjectType,
    subject_id: SubjectIdPath,
    *,
    request: Request,
    principal: AssignerDep,
    store: IamStoreDep,
    audit: AuditSinkDep,
) -> None:
    ctx = _context(request, principal, store, audit)
    await role_service.remove_role_binding(ctx, role_id, subject_type.subject(subject_id))


@router.put("/users/{user_id}/roles", response_model=UserRolesOut)
async def set_user_roles(
    user_id: UserIdPath,
    body: UserRolesIn,
    *,
    request: Request,
    principal: AssignerDep,
    store: IamStoreDep,
    audit: AuditSinkDep,
) -> UserRolesOut:
    """以 role_ids 为准整体替换用户直接绑定的角色。"""
    ctx = _context(request, principal, store, audit)
    return await role_service.set_user_roles(ctx, user_id, body)
