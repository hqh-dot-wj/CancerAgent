"""发布者、成员和命名空间的接口（docs/design/store-v1.md 4.3、4.9）。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, status

from app.accounts.deps import AdminAccount, OwnerAccount, OwnerOrAdmin
from app.deps import FactoryDep, SessionDep, SettingsDep
from app.enums import ActiveStatus
from app.pagination import DEFAULT_LIMIT, CursorPage, PageCursor, PageLimit
from app.publishers import invitations, management, members, namespaces
from app.publishers.deps import ClaimantOwner
from app.publishers.schemas import (
    InvitationCreate,
    InvitationCreatedOut,
    MembersOut,
    NamespaceClaim,
    NamespaceOut,
    PublisherCreate,
    PublisherCreatedOut,
    PublisherOut,
    PublisherUpdate,
)

router = APIRouter(tags=["publishers"])


@router.get("/publishers")
async def list_publishers(
    *,
    admin: AdminAccount,
    session: SessionDep,
    q: Annotated[str | None, Query(max_length=100, description="名称或显示名")] = None,
    publisher_status: Annotated[ActiveStatus | None, Query(alias="status")] = None,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_LIMIT,
) -> CursorPage[PublisherOut]:
    where = management.PublisherFilter(q=q, status=publisher_status)
    return await management.list_page(session, where, cursor=cursor, limit=limit)


@router.post("/publishers", status_code=status.HTTP_201_CREATED)
async def create_publisher(
    body: PublisherCreate,
    *,
    admin: AdminAccount,
    session: SessionDep,
    factory: FactoryDep,
    settings: SettingsDep,
) -> PublisherCreatedOut:
    return await management.create(session, factory, admin, body=body, settings=settings)


@router.get("/publishers/{name}")
async def get_publisher(name: str, *, admin: AdminAccount, session: SessionDep) -> PublisherOut:
    return await management.read(session, name)


@router.patch("/publishers/{name}")
async def update_publisher(
    name: str,
    body: PublisherUpdate,
    *,
    admin: AdminAccount,
    session: SessionDep,
) -> PublisherOut:
    return await management.update(session, admin, name, body)


@router.get("/publishers/{name}/members")
async def list_members(
    name: str,
    *,
    account: OwnerOrAdmin,
    session: SessionDep,
) -> MembersOut:
    return await members.list_all(session, name)


@router.post("/publishers/{name}/invitations", status_code=status.HTTP_201_CREATED)
async def create_invitation(
    name: str,
    body: InvitationCreate,
    *,
    account: OwnerOrAdmin,
    session: SessionDep,
    factory: FactoryDep,
    settings: SettingsDep,
) -> InvitationCreatedOut:
    return await invitations.invite(session, factory, account, name, body=body, settings=settings)


@router.delete(
    "/publishers/{name}/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_invitation(
    name: str,
    invitation_id: str,
    *,
    account: OwnerOrAdmin,
    session: SessionDep,
    factory: FactoryDep,
) -> None:
    """作废还没接受的邀请。"""
    await invitations.uninvite(session, factory, account, name, invitation_id=invitation_id)


@router.delete("/publishers/{name}/members/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    name: str,
    account_id: str,
    *,
    account: OwnerAccount,
    session: SessionDep,
    factory: FactoryDep,
) -> None:
    await members.remove(session, factory, account, name, account_id=account_id)


@router.get("/publishers/{name}/namespaces")
async def list_namespaces(
    name: str,
    *,
    account: OwnerOrAdmin,
    session: SessionDep,
) -> list[NamespaceOut]:
    return await namespaces.list_all(session, name)


@router.post("/publishers/{name}/namespaces", status_code=status.HTTP_201_CREATED)
async def claim_namespace(
    name: str,
    body: NamespaceClaim,
    *,
    account: OwnerOrAdmin,
    session: SessionDep,
    factory: FactoryDep,
    settings: SettingsDep,
) -> NamespaceOut:
    """owner 申领后要验证 DNS；仓库管理员分配的直接生效，保留的命名空间只能这样给。"""
    return await namespaces.claim(
        session, factory, account, name, namespace=body.namespace, settings=settings
    )


@router.post("/namespaces/{namespace}/verify", status_code=status.HTTP_202_ACCEPTED)
async def verify_namespace(
    namespace: str,
    *,
    account: ClaimantOwner,
    session: SessionDep,
    factory: FactoryDep,
) -> NamespaceOut:
    """申领它的发布者的 owner 才能调，别人 404。"""
    return await namespaces.request_verification(session, factory, account, namespace)


@router.delete("/namespaces/{namespace}")
async def revoke_namespace(
    namespace: str,
    *,
    admin: AdminAccount,
    session: SessionDep,
) -> NamespaceOut:
    """收回命名空间：以后传不了它下面的包，已经发布的不受影响。"""
    return await namespaces.revoke(session, admin, namespace)
