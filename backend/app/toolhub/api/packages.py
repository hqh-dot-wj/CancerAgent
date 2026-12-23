"""安装、升级、切换版本和技能内容的接口（docs/design/store-v1.md 7.2–7.7）。路径相对 /api/admin/v1。

- 卸载、启停、改设置沿用 tools.py；后台注册的工具用这里的接口报 409 TOOL_TYPE_MISMATCH；
- 升级、切换不用 If-Match：请求里带着目标版本和确认过的权限摘要值，行锁之内再比一遍。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from app.toolhub.admin import packages_service
from app.toolhub.admin.context import ETAG_HEADER, AdminContextDep
from app.toolhub.api.deps import (
    PRECONDITION_RESPONSES,
    IdempotencyKeyHeader,
    IfMatchHeader,
    ToolInstaller,
    ToolManager,
    ToolReader,
    install_guard,
    manage_guard,
    problem,
)
from app.toolhub.enums import InstallBlock
from app.toolhub.schemas import ToolOut
from app.toolhub.schemas.functions import FunctionConfigIn, FunctionSchemaProblem
from app.toolhub.schemas.packages import (
    PackageInstallIn,
    PackageProblem,
    PackageVersionIn,
    SkillFileContentOut,
    ToolPackageOut,
    ToolSkillOut,
)

INSTALL_PATH = "/tools/install"
TOOL_PACKAGE_PATH = "/tools/{tool_id}/package"
TOOL_SKILL_PATH = "/tools/{tool_id}/skill"
FILE_PATH_MAX_LENGTH = 1024

router = APIRouter()

_NOT_FOUND = problem(HTTPStatus.NOT_FOUND, "TOOL_NOT_FOUND")
_NOT_PACKAGE = problem(HTTPStatus.CONFLICT, "TOOL_TYPE_MISMATCH")
_CONTENT_CODES = (
    "PACKAGE_VERIFICATION_FAILED",
    "PACKAGE_INVALID",
    "PACKAGE_MANIFEST_MISMATCH",
    "PERMISSIONS_CHANGED",
)
_OUTAGES = problem(HTTPStatus.BAD_GATEWAY, "STORE_UNREACHABLE") | problem(
    HTTPStatus.SERVICE_UNAVAILABLE, "EXECUTOR_UNAVAILABLE", "PACKAGE_ARCHIVE_NOT_SAVED"
)


def _with_etag(response: Response, out: ToolOut) -> ToolOut:
    response.headers[ETAG_HEADER] = out.etag
    return out


@router.post(
    INSTALL_PATH,
    response_model=ToolOut,
    status_code=HTTPStatus.CREATED,
    dependencies=[Depends(install_guard)],
    responses=problem(HTTPStatus.NOT_FOUND, "STORE_NOT_ENABLED")
    | problem(
        HTTPStatus.CONFLICT,
        *InstallBlock,
        *_CONTENT_CODES,
        "TOOL_NAME_DUPLICATE",
        model=PackageProblem,
    )
    | _OUTAGES,
)
async def install_package_endpoint(
    data: PackageInstallIn,
    response: Response,
    *,
    principal: ToolInstaller,
    ctx: AdminContextDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> ToolOut:
    """下载、校验、核对权限以后装上，默认停用。失败时什么都不写。"""
    out = await packages_service.install_package(ctx, data, idempotency_key=idempotency_key)
    return _with_etag(response, out)


@router.get(TOOL_PACKAGE_PATH, response_model=ToolPackageOut, responses=_NOT_FOUND | _NOT_PACKAGE)
async def get_tool_package_endpoint(
    tool_id: str, *, principal: ToolReader, ctx: AdminContextDep
) -> ToolPackageOut:
    """当前版本、保留的版本、目录里更高的版本。"""
    return await packages_service.get_tool_package(ctx, tool_id)


@router.post(
    f"{TOOL_PACKAGE_PATH}/upgrade",
    response_model=ToolOut,
    dependencies=[Depends(install_guard)],
    responses=problem(HTTPStatus.NOT_FOUND, "TOOL_NOT_FOUND", "STORE_NOT_ENABLED")
    | problem(
        HTTPStatus.CONFLICT,
        "TOOL_TYPE_MISMATCH",
        "PACKAGE_VERSION_NOT_NEWER",
        *InstallBlock,
        *_CONTENT_CODES,
        "PACKAGE_SECRETS_UNREADABLE",
        model=PackageProblem,
    )
    | _OUTAGES,
)
async def upgrade_package_endpoint(
    tool_id: str,
    data: PackageVersionIn,
    response: Response,
    *,
    principal: ToolInstaller,
    ctx: AdminContextDep,
) -> ToolOut:
    """所有绑定马上改用新版本。被吊销的工具升级后变成停用，由管理员启用。"""
    return _with_etag(response, await packages_service.upgrade_package(ctx, tool_id, data))


@router.post(
    f"{TOOL_PACKAGE_PATH}/activate",
    response_model=ToolOut,
    dependencies=[Depends(install_guard)],
    responses=problem(HTTPStatus.NOT_FOUND, "TOOL_NOT_FOUND", "PACKAGE_VERSION_NOT_FOUND")
    | problem(
        HTTPStatus.CONFLICT,
        "TOOL_TYPE_MISMATCH",
        "PACKAGE_VERSION_REVOKED",
        "PERMISSIONS_CHANGED",
        "PACKAGE_SECRETS_UNREADABLE",
    )
    | problem(HTTPStatus.SERVICE_UNAVAILABLE, "PACKAGE_ARCHIVE_UNAVAILABLE"),
)
async def activate_package_endpoint(
    tool_id: str,
    data: PackageVersionIn,
    response: Response,
    *,
    principal: ToolInstaller,
    ctx: AdminContextDep,
) -> ToolOut:
    """切换到保留着的另一个版本。已经是当前版本的原样返回。"""
    return _with_etag(response, await packages_service.activate_package(ctx, tool_id, data))


@router.put(
    f"{TOOL_PACKAGE_PATH}/config",
    response_model=ToolOut,
    dependencies=[Depends(manage_guard)],
    responses=problem(
        HTTPStatus.BAD_REQUEST,
        "FUNCTION_CONFIG_INVALID",
        "SECRET_TOO_SHORT",
        "CREDENTIAL_MODE_MISMATCH",
        model=FunctionSchemaProblem,
    )
    | _NOT_FOUND
    | _NOT_PACKAGE
    | PRECONDITION_RESPONSES,
)
async def update_package_config_endpoint(
    tool_id: str,
    data: FunctionConfigIn,
    response: Response,
    *,
    principal: ToolManager,
    ctx: AdminContextDep,
    if_match: IfMatchHeader = None,
) -> ToolOut:
    """工具级的配置和密钥，规则同函数工具的（executor-v1.md 10.4）。If-Match 是工具的 etag。"""
    out = await packages_service.update_package_config(ctx, tool_id, data, if_match=if_match)
    return _with_etag(response, out)


@router.get(TOOL_SKILL_PATH, response_model=ToolSkillOut, responses=_NOT_FOUND | _NOT_PACKAGE)
async def get_tool_skill_endpoint(
    tool_id: str, *, principal: ToolReader, ctx: AdminContextDep
) -> ToolSkillOut:
    """SKILL.md 和技能目录的文件列表。"""
    return await packages_service.get_tool_skill(ctx, tool_id)


@router.get(
    f"{TOOL_SKILL_PATH}/file",
    response_model=SkillFileContentOut,
    responses=problem(HTTPStatus.NOT_FOUND, "TOOL_NOT_FOUND", "PACKAGE_FILE_NOT_FOUND")
    | _NOT_PACKAGE
    | problem(HTTPStatus.SERVICE_UNAVAILABLE, "PACKAGE_ARCHIVE_UNAVAILABLE"),
)
async def get_skill_file_endpoint(
    tool_id: str,
    path: Annotated[str, Query(min_length=1, max_length=FILE_PATH_MAX_LENGTH)],
    *,
    principal: ToolReader,
    ctx: AdminContextDep,
) -> SkillFileContentOut:
    """技能目录里的一个文件；二进制文件只有大小，没有内容。"""
    return await packages_service.get_skill_file(ctx, tool_id, path)
