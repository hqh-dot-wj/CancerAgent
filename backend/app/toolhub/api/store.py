"""仓库目录和同步状态的接口（docs/design/store-v1.md 7.7）。路径相对 /api/admin/v1。

- 没启用仓库（TOOLHUB_STORE_ENABLED=false）时一律 404 STORE_NOT_ENABLED，后台据此不显示菜单；
- 后台浏览器不直接连仓库：README、图标由平台下载、校验过再返回。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from app.core.pagination import CursorPage
from app.iam.deps import app_settings
from app.toolhub.admin import store_service
from app.toolhub.admin.context import ETAG_HEADER, AdminContextDep
from app.toolhub.api.deps import (
    DEFAULT_PAGE_LIMIT,
    NameQuery,
    PageCursor,
    PageLimit,
    ToolInstaller,
    ToolReader,
    install_guard,
    problem,
    read_guard,
)
from app.toolhub.enums import RiskLevel, ToolType
from app.toolhub.package_errors import store_not_enabled
from app.toolhub.schemas.store import (
    StorePackageItem,
    StorePackageOut,
    StoreReadmeOut,
    StoreStatusOut,
    StoreVersionOut,
)

STORE_PATH = "/store"
PACKAGE_PATH = f"{STORE_PATH}/packages/{{namespace}}/{{name}}"
VERSION_PATH = f"{PACKAGE_PATH}/versions/{{version}}"

PNG_MEDIA_TYPE = "image/png"
# 一个版本的图标不会变；只给登录过的浏览器缓存
_ICON_CACHE_CONTROL = "private, max-age=86400, immutable"

router = APIRouter()


def require_store_enabled(request: Request) -> None:
    """排在权限守卫之后：没有权限的先报 401、403。"""
    if not app_settings(request).toolhub_store_enabled:
        raise store_not_enabled()


_READ = [Depends(read_guard), Depends(require_store_enabled)]
_INSTALL = [Depends(install_guard), Depends(require_store_enabled)]
_DISABLED = problem(HTTPStatus.NOT_FOUND, "STORE_NOT_ENABLED")
_FILE_RESPONSES = (
    problem(
        HTTPStatus.NOT_FOUND,
        "STORE_NOT_ENABLED",
        "STORE_VERSION_NOT_FOUND",
        "PACKAGE_FILE_NOT_FOUND",
    )
    | problem(HTTPStatus.CONFLICT, "STORE_INDEX_STALE", "PACKAGE_VERIFICATION_FAILED")
    | problem(HTTPStatus.BAD_GATEWAY, "STORE_UNREACHABLE")
)


@router.get(
    f"{STORE_PATH}/status",
    response_model=StoreStatusOut,
    dependencies=_READ,
    responses=_DISABLED,
)
async def get_store_status_endpoint(
    *, principal: ToolReader, ctx: AdminContextDep
) -> StoreStatusOut:
    """同步状态和最近的吊销。"""
    return await store_service.get_status(ctx)


@router.post(
    f"{STORE_PATH}/sync",
    response_model=StoreStatusOut,
    status_code=HTTPStatus.ACCEPTED,
    dependencies=_INSTALL,
    responses=_DISABLED | problem(HTTPStatus.SERVICE_UNAVAILABLE, "STORE_SYNC_UNAVAILABLE"),
)
async def sync_store_endpoint(*, principal: ToolInstaller, ctx: AdminContextDep) -> StoreStatusOut:
    """投递一次同步；已经有一次在跑时不再投递。"""
    return await store_service.request_sync(ctx)


@router.get(
    f"{STORE_PATH}/packages",
    response_model=CursorPage[StorePackageItem],
    dependencies=_READ,
    responses=_DISABLED,
)
async def list_store_packages_endpoint(
    *,
    principal: ToolReader,
    ctx: AdminContextDep,
    q: NameQuery = None,
    package_type: Annotated[ToolType | None, Query(alias="type")] = None,
    risk: Annotated[RiskLevel | None, Query()] = None,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
) -> CursorPage[StorePackageItem]:
    """最近更新的在前；q 按显示名和包 ID 包含匹配，risk 取最新正式版的。"""
    filters = store_service.StoreFilters(q=q, package_type=package_type, risk=risk)
    return await store_service.list_packages(ctx, filters, cursor=cursor, limit=limit)


@router.get(
    PACKAGE_PATH,
    response_model=StorePackageOut,
    dependencies=_READ,
    responses=problem(HTTPStatus.NOT_FOUND, "STORE_NOT_ENABLED", "STORE_PACKAGE_NOT_FOUND"),
)
async def get_store_package_endpoint(
    namespace: str, name: str, *, principal: ToolReader, ctx: AdminContextDep
) -> StorePackageOut:
    return await store_service.get_package(ctx, f"{namespace}/{name}")


@router.get(
    VERSION_PATH,
    response_model=StoreVersionOut,
    dependencies=_READ,
    responses=problem(HTTPStatus.NOT_FOUND, "STORE_NOT_ENABLED", "STORE_VERSION_NOT_FOUND"),
)
async def get_store_version_endpoint(
    namespace: str, name: str, version: str, *, principal: ToolReader, ctx: AdminContextDep
) -> StoreVersionOut:
    """权限摘要、不能安装的原因；装过这个包时，再附上和当前版本的权限差异。"""
    return await store_service.get_version(ctx, f"{namespace}/{name}", version)


@router.get(
    f"{VERSION_PATH}/readme",
    response_model=StoreReadmeOut,
    dependencies=_READ,
    responses=_FILE_RESPONSES,
)
async def get_store_readme_endpoint(
    namespace: str, name: str, version: str, *, principal: ToolReader, ctx: AdminContextDep
) -> StoreReadmeOut:
    """README 的 Markdown 原文。"""
    return await store_service.get_readme(ctx, f"{namespace}/{name}", version)


@router.get(
    f"{VERSION_PATH}/icon",
    response_class=Response,
    dependencies=_READ,
    responses={HTTPStatus.OK: {"content": {PNG_MEDIA_TYPE: {}}}} | _FILE_RESPONSES,
)
async def get_store_icon_endpoint(
    namespace: str, name: str, version: str, *, principal: ToolReader, ctx: AdminContextDep
) -> Response:
    icon = await store_service.get_icon(ctx, f"{namespace}/{name}", version)
    headers = {"Cache-Control": _ICON_CACHE_CONTROL, ETAG_HEADER: f'"{icon.sha256}"'}
    return Response(icon.content, media_type=PNG_MEDIA_TYPE, headers=headers)
