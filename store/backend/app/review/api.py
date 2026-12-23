"""审核队列、审核和吊销的接口（docs/design/store-v1.md 4.7–4.9）。都只给仓库人员用。

吊销整个发布者会顺带停用它，和停用发布者一样只有仓库管理员能做。
"""

from __future__ import annotations

from fastapi import APIRouter, status

from app.accounts.deps import AdminAccount, StaffAccount
from app.deps import FactoryDep, SessionDep, SettingsDep
from app.packages.access import package_id_of, version_label_of
from app.packages.api import VERSION_PATH
from app.packages.schemas import VersionBrief
from app.packages.writes import WriteContext
from app.pagination import DEFAULT_LIMIT, CursorPage, PageCursor, PageLimit
from app.review import claims, decisions, revocations
from app.review.schemas import (
    ApproveRequest,
    RejectRequest,
    ReviewQueueItem,
    RevokeOut,
    RevokeRequest,
)

router = APIRouter(tags=["reviews"])


@router.get("/reviews")
async def list_reviews(
    *,
    staff: StaffAccount,
    session: SessionDep,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_LIMIT,
) -> CursorPage[ReviewQueueItem]:
    """待审核的版本，先上传的在前。"""
    return await claims.list_queue(session, cursor=cursor, limit=limit)


@router.post("/reviews/{version_id}/claim")
async def claim_review(
    version_id: str,
    *,
    staff: StaffAccount,
    session: SessionDep,
    factory: FactoryDep,
    settings: SettingsDep,
) -> ReviewQueueItem:
    """认领；自己已经认领的，重新计时。"""
    ctx = WriteContext(session, factory, staff)
    return await claims.claim_version(ctx, version_id, minutes=settings.review_claim_minutes)


@router.post("/reviews/{version_id}/approve")
async def approve_version(
    version_id: str,
    body: ApproveRequest,
    *,
    staff: StaffAccount,
    session: SessionDep,
    factory: FactoryDep,
) -> VersionBrief:
    ctx = WriteContext(session, factory, staff)
    return await decisions.approve_version(ctx, version_id, body)


@router.post("/reviews/{version_id}/reject")
async def reject_version(
    version_id: str,
    body: RejectRequest,
    *,
    staff: StaffAccount,
    session: SessionDep,
    factory: FactoryDep,
) -> VersionBrief:
    ctx = WriteContext(session, factory, staff)
    return await decisions.reject_version(ctx, version_id, body)


@router.post("/reviews/{version_id}/recheck", status_code=status.HTTP_202_ACCEPTED)
async def recheck_version(
    version_id: str,
    *,
    staff: StaffAccount,
    session: SessionDep,
    factory: FactoryDep,
) -> VersionBrief:
    """重新跑自动检查：待审核的、检查没通过的都可以。"""
    return await decisions.recheck_version(WriteContext(session, factory, staff), version_id)


@router.post(VERSION_PATH + "/revoke", status_code=status.HTTP_202_ACCEPTED)
async def revoke_version(
    namespace: str,
    name: str,
    version: str,
    body: RevokeRequest,
    *,
    staff: StaffAccount,
    session: SessionDep,
    factory: FactoryDep,
) -> RevokeOut:
    ctx = WriteContext(session, factory, staff)
    label = version_label_of(namespace, name, version)
    return await revocations.revoke_version(ctx, label, body)


@router.post("/packages/{namespace}/{name}/revoke", status_code=status.HTTP_202_ACCEPTED)
async def revoke_package(
    namespace: str,
    name: str,
    body: RevokeRequest,
    *,
    staff: StaffAccount,
    session: SessionDep,
    factory: FactoryDep,
) -> RevokeOut:
    """吊销一个包的全部版本；还没走完流程的直接驳回。"""
    ctx = WriteContext(session, factory, staff)
    return await revocations.revoke_package(ctx, package_id_of(namespace, name), body)


@router.post("/publishers/{name}/revoke", status_code=status.HTTP_202_ACCEPTED)
async def revoke_publisher(
    name: str,
    body: RevokeRequest,
    *,
    admin: AdminAccount,
    session: SessionDep,
    factory: FactoryDep,
) -> RevokeOut:
    """吊销一个发布者的全部包，同时停用这个发布者。"""
    ctx = WriteContext(session, factory, admin)
    return await revocations.revoke_publisher(ctx, name, body)
