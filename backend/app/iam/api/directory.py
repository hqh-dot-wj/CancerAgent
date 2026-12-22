"""选人接口（设计 5.2 末尾）：授权、加成员、选转移对象时按关键字找用户和部门。

只返回启用中的用户和部门，不返回全员；type 指定时只搜一类。
按 id 批量查姓名只要求登录，结果不含邮箱（directory_service.py）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import StringConstraints

from app.iam import directory_service, user_service
from app.iam.deps import IamStoreDep, PrincipalDep, require_permission
from app.iam.schemas.common import SubjectOut
from app.iam.schemas.directory import (
    DIRECTORY_LIMIT_DEFAULT,
    DIRECTORY_LIMIT_MAX,
    DIRECTORY_QUERY_MAX_LENGTH,
    DIRECTORY_RESOLVE_MAX,
    USER_ID_MAX_LENGTH,
    DirectoryType,
    UserNameOut,
)

router = APIRouter(prefix="/api/admin/v1/iam", tags=["admin-iam-directory"])

directory_guard = require_permission("iam.directory.read")


@router.get(
    "/directory/search",
    response_model=list[SubjectOut],
    dependencies=[Depends(directory_guard)],
)
async def search_directory_endpoint(
    *,
    store: IamStoreDep,
    q: Annotated[str, Query(min_length=1, max_length=DIRECTORY_QUERY_MAX_LENGTH)],
    kind: Annotated[
        DirectoryType | None, Query(alias="type", description="只搜用户或只搜部门")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=DIRECTORY_LIMIT_MAX)] = DIRECTORY_LIMIT_DEFAULT,
) -> list[SubjectOut]:
    """不指定 type 时两类分摊 limit，指定时 limit 全给这一类。"""
    return await user_service.search_directory(store, q, limit=limit, kind=kind)


UserIdItem = Annotated[str, StringConstraints(min_length=1, max_length=USER_ID_MAX_LENGTH)]


@router.get("/directory/users", response_model=list[UserNameOut])
async def resolve_directory_users_endpoint(
    *,
    principal: PrincipalDep,
    store: IamStoreDep,
    ids: Annotated[list[UserIdItem], Query(min_length=1, max_length=DIRECTORY_RESOLVE_MAX)],
) -> list[UserNameOut]:
    """1–100 个 id，去重；停用的用户也返回，查不到（含已删除）的不返回。"""
    return await directory_service.resolve_user_names(store, ids)
