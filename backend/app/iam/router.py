"""iam 模块 - HTTP 路由汇总，只做参数解析和权限入口。

子路由在 app/iam/api/ 下按领域实现，各自带完整前缀，这里原样 include。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.iam.api.audit import router as audit_router
from app.iam.api.auth import router as auth_router
from app.iam.api.directory import router as directory_router
from app.iam.api.grants import router as grants_router
from app.iam.api.groups import router as groups_router
from app.iam.api.roles import router as roles_router
from app.iam.api.users import router as users_router

iam_router = APIRouter()
iam_router.include_router(auth_router)
iam_router.include_router(users_router)
iam_router.include_router(groups_router)
iam_router.include_router(directory_router)
iam_router.include_router(audit_router)
iam_router.include_router(roles_router)
iam_router.include_router(grants_router)
