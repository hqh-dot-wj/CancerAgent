"""包和版本的接口（docs/design/store-v1.md 4.5、4.7、4.9）。

包 ID 里有一个斜杠，路径上写成两段：/packages/{namespace}/{name}。发布者只看得到自己的包，
别人的和不存在的一样 404；仓库人员都看得到。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, UploadFile, status

from app.accounts.deps import Account
from app.deps import FactoryDep, SessionDep, SettingsDep, StorageDep
from app.enums import PackageType, VersionStatus
from app.errors import PackageProblem
from app.packages import compare, files, queries, uploads, withdrawal
from app.packages.access import package_id_of, version_label_of
from app.packages.schemas import (
    ChangesOut,
    FileContentOut,
    FileDiffOut,
    FileOut,
    PackageDetail,
    PackageListItem,
    UploadOut,
    VersionBrief,
    VersionDetail,
)
from app.packages.upload_body import UploadRoute
from app.packages.writes import WriteContext
from app.pagination import DEFAULT_LIMIT, CursorPage, PageCursor, PageLimit

VERSION_PATH = "/packages/{namespace}/{name}/versions/{version}"
PATH_MAX_LENGTH = 1024
FilePath = Annotated[str, Query(max_length=PATH_MAX_LENGTH, description="包内路径")]

router = APIRouter(tags=["packages"])
upload_router = APIRouter(route_class=UploadRoute)


@router.get("/packages")
async def list_packages(
    *,
    account: Account,
    session: SessionDep,
    q: Annotated[str | None, Query(max_length=100, description="包 ID 或显示名")] = None,
    publisher: Annotated[
        str | None, Query(max_length=64, description="发布者的 name，仓库人员用")
    ] = None,
    package_type: Annotated[PackageType | None, Query(alias="type")] = None,
    version_status: Annotated[
        VersionStatus | None, Query(alias="status", description="最近一次上传的版本的状态")
    ] = None,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_LIMIT,
) -> CursorPage[PackageListItem]:
    """发布者账号只列自己的包，仓库人员列全部。"""
    wanted = queries.PackageFilter(
        q=q, publisher=publisher, package_type=package_type, version_status=version_status
    )
    return await queries.list_packages(session, account, wanted, cursor=cursor, limit=limit)


@upload_router.post(
    "/packages/uploads",
    status_code=status.HTTP_201_CREATED,
    responses={400: {"model": PackageProblem, "description": "包不合规，issues 逐条列出"}},
    form_limits={"max_files": 1, "max_fields": 0},
)
async def upload_package(
    file: UploadFile,
    *,
    account: Account,
    session: SessionDep,
    factory: FactoryDep,
    storage: StorageDep,
    settings: SettingsDep,
) -> UploadOut:
    ctx = WriteContext(session, factory, account)
    return await uploads.upload_package(ctx, file, storage=storage, settings=settings)


router.include_router(upload_router)


@router.get("/packages/{namespace}/{name}")
async def get_package(
    namespace: str,
    name: str,
    *,
    account: Account,
    session: SessionDep,
) -> PackageDetail:
    return await queries.get_package(session, account, package_id_of(namespace, name))


@router.get(VERSION_PATH)
async def get_version(
    namespace: str,
    name: str,
    version: str,
    *,
    account: Account,
    session: SessionDep,
) -> VersionDetail:
    label = version_label_of(namespace, name, version)
    return await queries.get_version(session, account, label)


@router.get(VERSION_PATH + "/files")
async def list_files(
    namespace: str,
    name: str,
    version: str,
    *,
    account: Account,
    session: SessionDep,
    storage: StorageDep,
) -> list[FileOut]:
    label = version_label_of(namespace, name, version)
    return await files.list_files(session, storage, account, label)


@router.get(VERSION_PATH + "/file")
async def get_file(
    namespace: str,
    name: str,
    version: str,
    path: FilePath,
    *,
    account: Account,
    session: SessionDep,
    storage: StorageDep,
    full: Annotated[bool, Query(description="太大的文本也给全文")] = False,
) -> FileContentOut:
    label = version_label_of(namespace, name, version)
    return await files.get_file(session, storage, account, label, path=path, full=full)


@router.get(VERSION_PATH + "/changes")
async def get_changes(
    namespace: str,
    name: str,
    version: str,
    *,
    account: Account,
    session: SessionDep,
    storage: StorageDep,
) -> ChangesOut:
    label = version_label_of(namespace, name, version)
    return await compare.list_changes(session, storage, account, label)


@router.get(VERSION_PATH + "/diff")
async def get_file_diff(
    namespace: str,
    name: str,
    version: str,
    path: FilePath,
    *,
    account: Account,
    session: SessionDep,
    storage: StorageDep,
) -> FileDiffOut:
    """一个文本文件和上一个已发布版本的差异；没有上一个版本时 404 NO_BASE_VERSION。"""
    label = version_label_of(namespace, name, version)
    return await compare.diff_file(session, storage, account, label, path=path)


@router.post(VERSION_PATH + "/withdraw", status_code=status.HTTP_202_ACCEPTED)
async def withdraw_version(
    namespace: str,
    name: str,
    version: str,
    *,
    account: Account,
    session: SessionDep,
    factory: FactoryDep,
) -> VersionBrief:
    label = version_label_of(namespace, name, version)
    return await withdrawal.withdraw_version(WriteContext(session, factory, account), label)


@router.post(VERSION_PATH + "/restore", status_code=status.HTTP_202_ACCEPTED)
async def restore_version(
    namespace: str,
    name: str,
    version: str,
    *,
    account: Account,
    session: SessionDep,
    factory: FactoryDep,
) -> VersionBrief:
    label = version_label_of(namespace, name, version)
    return await withdrawal.restore_version(WriteContext(session, factory, account), label)
