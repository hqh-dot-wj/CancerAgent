"""部门与成员管理接口（设计 5.3）。

每个接口都在 dependencies 里挂权限守卫：它最先执行，未登录 401、缺权限码 403（并记拒绝审计）。
部门规则、审计在 app.iam.group_service。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from app.core.pagination import CursorPage
from app.iam import group_service
from app.iam.deps import IamStoreDep, require_permission
from app.iam.group_service import AdminContextDep
from app.iam.schemas.groups import GroupCreateIn, GroupOut, GroupUpdateIn, MemberOut, MembersAddIn
from app.iam.schemas.users import ID_MAX_LENGTH

DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100
QUERY_MAX_LENGTH = 128

router = APIRouter(prefix="/api/admin/v1/iam", tags=["admin-iam-groups"])

read_guard = require_permission("iam.group.read")
manage_guard = require_permission("iam.group.manage")

GroupIdPath = Annotated[str, Path(min_length=1, max_length=ID_MAX_LENGTH)]
UserIdPath = Annotated[str, Path(min_length=1, max_length=ID_MAX_LENGTH)]


@router.get("/groups", response_model=list[GroupOut], dependencies=[Depends(read_guard)])
async def list_groups_endpoint(store: IamStoreDep) -> list[GroupOut]:
    """全量返回，前端建树。"""
    return await group_service.list_groups(store)


@router.post(
    "/groups",
    response_model=GroupOut,
    status_code=HTTPStatus.CREATED,
    dependencies=[Depends(manage_guard)],
)
async def create_group_endpoint(data: GroupCreateIn, ctx: AdminContextDep) -> GroupOut:
    return await group_service.create_group(ctx, data)


@router.patch("/groups/{group_id}", response_model=GroupOut, dependencies=[Depends(manage_guard)])
async def update_group_endpoint(
    group_id: GroupIdPath, data: GroupUpdateIn, ctx: AdminContextDep
) -> GroupOut:
    """parent_id 显式传 null 移到顶层，不传不移动。"""
    return await group_service.update_group(ctx, group_id, data)


@router.delete(
    "/groups/{group_id}",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(manage_guard)],
)
async def delete_group_endpoint(group_id: GroupIdPath, ctx: AdminContextDep) -> None:
    await group_service.delete_group(ctx, group_id)


@router.get(
    "/groups/{group_id}/members",
    response_model=CursorPage[MemberOut],
    dependencies=[Depends(read_guard)],
)
async def list_group_members_endpoint(
    group_id: GroupIdPath,
    *,
    store: IamStoreDep,
    include_descendants: Annotated[bool, Query(description="含下级部门的成员")] = False,
    q: Annotated[str | None, Query(max_length=QUERY_MAX_LENGTH)] = None,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> CursorPage[MemberOut]:
    return await group_service.group_members(
        store,
        group_id,
        include_descendants=include_descendants,
        q=q,
        cursor=cursor,
        limit=limit,
    )


@router.post(
    "/groups/{group_id}/members",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(manage_guard)],
)
async def add_group_members_endpoint(
    group_id: GroupIdPath, data: MembersAddIn, ctx: AdminContextDep
) -> None:
    await group_service.add_members(ctx, group_id, data.user_ids)


@router.delete(
    "/groups/{group_id}/members/{user_id}",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(manage_guard)],
)
async def remove_group_member_endpoint(
    group_id: GroupIdPath, user_id: UserIdPath, ctx: AdminContextDep
) -> None:
    await group_service.remove_member(ctx, group_id, user_id)
