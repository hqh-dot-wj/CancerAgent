"""用户与会话管理接口（设计 5.2）。

每个接口都在 dependencies 里挂权限守卫：它最先执行，未登录 401、缺权限码 403（并记拒绝审计）。
账号规则、审计在 app.iam.user_service；返回初始密码的响应禁止缓存。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response

from app.core.config import Settings
from app.core.pagination import CursorPage
from app.iam import user_service
from app.iam.deps import IamStoreDep, app_settings, require_permission
from app.iam.group_service import AdminContextDep
from app.iam.ports import UserFilter, UserStatus
from app.iam.resources import BoundResourcesDep
from app.iam.schemas.users import (
    ID_MAX_LENGTH,
    InitialPasswordOut,
    SessionOut,
    UserCreatedOut,
    UserCreateIn,
    UserOut,
    UserUpdateIn,
)

DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100
QUERY_MAX_LENGTH = 128
SESSION_ID_MAX_LENGTH = 128
CACHE_CONTROL = "Cache-Control"
NO_STORE = "no-store"

router = APIRouter(prefix="/api/admin/v1/iam", tags=["admin-iam-users"])

read_guard = require_permission("iam.user.read")
create_guard = require_permission("iam.user.create")
update_guard = require_permission("iam.user.update")
disable_guard = require_permission("iam.user.disable")
reset_password_guard = require_permission("iam.user.reset_password")
delete_guard = require_permission("iam.user.delete")
session_read_guard = require_permission("iam.session.read")
session_revoke_guard = require_permission("iam.session.revoke")

UserIdPath = Annotated[str, Path(min_length=1, max_length=ID_MAX_LENGTH)]
SettingsDep = Annotated[Settings, Depends(app_settings)]


async def user_filters(
    *,
    q: Annotated[
        str | None, Query(max_length=QUERY_MAX_LENGTH, description="用户名、姓名或邮箱，模糊匹配")
    ] = None,
    status: Annotated[UserStatus | None, Query()] = None,
    group_id: Annotated[str | None, Query(max_length=ID_MAX_LENGTH)] = None,
    include_descendants: Annotated[bool, Query(description="按部门筛选时含下级部门成员")] = True,
    role_id: Annotated[
        str | None, Query(max_length=ID_MAX_LENGTH, description="直接绑定了该角色")
    ] = None,
) -> UserFilter:
    return UserFilter(
        q=q,
        status=status,
        group_id=group_id or None,
        include_descendants=include_descendants,
        role_id=role_id or None,
    )


FiltersDep = Annotated[UserFilter, Depends(user_filters)]


@router.get("/users", response_model=CursorPage[UserOut], dependencies=[Depends(read_guard)])
async def list_users_endpoint(
    *,
    store: IamStoreDep,
    filters: FiltersDep,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> CursorPage[UserOut]:
    """按创建时间倒序翻页。"""
    return await user_service.list_users(store, filters, cursor=cursor, limit=limit)


@router.post(
    "/users",
    response_model=UserCreatedOut,
    status_code=HTTPStatus.CREATED,
    dependencies=[Depends(create_guard)],
)
async def create_user_endpoint(
    data: UserCreateIn, ctx: AdminContextDep, settings: SettingsDep, response: Response
) -> UserCreatedOut:
    response.headers[CACHE_CONTROL] = NO_STORE
    return await user_service.create_user(ctx, data, min_length=settings.password_min_length)


@router.get("/users/{user_id}", response_model=UserOut, dependencies=[Depends(read_guard)])
async def get_user_endpoint(user_id: UserIdPath, store: IamStoreDep) -> UserOut:
    return await user_service.get_user(store, user_id)


@router.patch("/users/{user_id}", response_model=UserOut, dependencies=[Depends(update_guard)])
async def update_user_endpoint(
    user_id: UserIdPath, data: UserUpdateIn, ctx: AdminContextDep
) -> UserOut:
    return await user_service.update_user(ctx, user_id, data)


@router.post(
    "/users/{user_id}/disable", response_model=UserOut, dependencies=[Depends(disable_guard)]
)
async def disable_user_endpoint(user_id: UserIdPath, ctx: AdminContextDep) -> UserOut:
    return await user_service.disable_user(ctx, user_id)


@router.post(
    "/users/{user_id}/enable", response_model=UserOut, dependencies=[Depends(disable_guard)]
)
async def enable_user_endpoint(user_id: UserIdPath, ctx: AdminContextDep) -> UserOut:
    return await user_service.enable_user(ctx, user_id)


@router.post(
    "/users/{user_id}/unlock", response_model=UserOut, dependencies=[Depends(disable_guard)]
)
async def unlock_user_endpoint(user_id: UserIdPath, ctx: AdminContextDep) -> UserOut:
    return await user_service.unlock_user(ctx, user_id)


@router.post(
    "/users/{user_id}/reset-password",
    response_model=InitialPasswordOut,
    dependencies=[Depends(reset_password_guard)],
)
async def reset_password_endpoint(
    user_id: UserIdPath, ctx: AdminContextDep, settings: SettingsDep, response: Response
) -> InitialPasswordOut:
    response.headers[CACHE_CONTROL] = NO_STORE
    return await user_service.reset_password(ctx, user_id, min_length=settings.password_min_length)


@router.delete(
    "/users/{user_id}", status_code=HTTPStatus.NO_CONTENT, dependencies=[Depends(delete_guard)]
)
async def delete_user_endpoint(
    user_id: UserIdPath,
    ctx: AdminContextDep,
    resources: BoundResourcesDep,
    transfer_to: Annotated[
        str | None, Query(max_length=ID_MAX_LENGTH, description="名下资源的接收人（用户 id）")
    ] = None,
) -> None:
    await user_service.delete_user(ctx, resources, user_id, transfer_to=transfer_to or None)


@router.get(
    "/users/{user_id}/sessions",
    response_model=list[SessionOut],
    dependencies=[Depends(session_read_guard)],
)
async def list_user_sessions_endpoint(
    user_id: UserIdPath, ctx: AdminContextDep
) -> list[SessionOut]:
    return await user_service.user_sessions(ctx, user_id)


@router.delete(
    "/users/{user_id}/sessions/{session_id}",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(session_revoke_guard)],
)
async def revoke_session_endpoint(
    user_id: UserIdPath,
    session_id: Annotated[str, Path(min_length=1, max_length=SESSION_ID_MAX_LENGTH)],
    ctx: AdminContextDep,
) -> None:
    await user_service.revoke_session(ctx, user_id, session_id)


@router.delete(
    "/users/{user_id}/sessions",
    status_code=HTTPStatus.NO_CONTENT,
    dependencies=[Depends(session_revoke_guard)],
)
async def revoke_all_sessions_endpoint(user_id: UserIdPath, ctx: AdminContextDep) -> None:
    await user_service.revoke_all_sessions(ctx, user_id)
