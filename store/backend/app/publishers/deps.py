"""命名空间的守卫（docs/design/store-v1.md 4.2 的权限表）。别的守卫在 accounts/deps.py。"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.deps import Account, CurrentAccount, deny_access
from app.deps import SessionDep
from app.enums import MemberRole
from app.publishers.challenge import is_namespace
from app.publishers.errors import namespace_not_found
from app.publishers.tables import NamespaceTable


async def _claimant_id(session: AsyncSession, namespace: str) -> str | None:
    if not is_namespace(namespace):
        return None
    stmt = select(NamespaceTable.publisher_id).where(NamespaceTable.name == namespace)
    return await session.scalar(stmt)


async def claimant_owner(
    namespace: str, request: Request, session: SessionDep, account: Account
) -> CurrentAccount:
    """申领它的发布者的负责人。别人一律 404，看不出这个命名空间有没有人申领。"""
    claimant_id = await _claimant_id(session, namespace)
    membership = account.membership
    is_owner = membership is not None and membership.role is MemberRole.OWNER
    if claimant_id is None or not is_owner or not account.is_member_of(claimant_id):
        raise await deny_access(request, session, account, namespace_not_found())
    return account


ClaimantOwner = Annotated[CurrentAccount, Depends(claimant_owner)]
