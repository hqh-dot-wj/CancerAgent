"""发布者的成员：列表和移除（docs/design/store-v1.md 4.2、4.3）。

一个账号只属于一个发布者，移除成员就是停用他的账号；以后可以用原来的邮箱重新邀请，
管理员停用的除外，所以移除时只改 status，不动 disabled_by_staff。
"""

from __future__ import annotations

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.deps import CurrentAccount
from app.accounts.rows import lock_account
from app.accounts.sessions import delete_account_sessions
from app.accounts.tables import StoreAccountTable
from app.audit import AuditEvent, audit_denial, record
from app.enums import ActiveStatus, MemberRole
from app.ids import utcnow
from app.publishers.access import require_active_publisher
from app.publishers.errors import last_owner, member_not_found
from app.publishers.rows import cancel_invitations_by, find_publisher, lock_publisher
from app.publishers.schemas import InvitationOut, MemberOut, MembersOut
from app.publishers.tables import PublisherInvitationTable, PublisherMemberTable


async def list_all(session: AsyncSession, name: str) -> MembersOut:
    """成员，和还能接受的邀请，先来的在前。"""
    publisher = await find_publisher(session, name)
    members = await session.execute(
        select(PublisherMemberTable, StoreAccountTable)
        .join(StoreAccountTable, StoreAccountTable.id == PublisherMemberTable.account_id)
        .where(PublisherMemberTable.publisher_id == publisher.id)
        .order_by(PublisherMemberTable.created_at, PublisherMemberTable.account_id)
    )
    invitations = await session.scalars(
        select(PublisherInvitationTable)
        .where(
            PublisherInvitationTable.publisher_id == publisher.id,
            PublisherInvitationTable.accepted_at.is_(None),
            PublisherInvitationTable.expires_at > utcnow(),
        )
        .order_by(PublisherInvitationTable.created_at, PublisherInvitationTable.id)
    )
    return MembersOut(
        members=[_member_out(member, account) for member, account in members],
        invitations=[_invitation_out(row) for row in invitations],
    )


def _member_out(member: PublisherMemberTable, account: StoreAccountTable) -> MemberOut:
    return MemberOut(
        account_id=account.id,
        email=account.email,
        display_name=account.display_name,
        role=MemberRole(member.role),
        created_at=member.created_at,
    )


def _invitation_out(row: PublisherInvitationTable) -> InvitationOut:
    return InvitationOut(
        id=row.id,
        email=row.email,
        role=MemberRole(row.role),
        created_at=row.created_at,
        expires_at=row.expires_at,
    )


async def remove(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    owner: CurrentAccount,
    name: str,
    *,
    account_id: str,
) -> None:
    """删成员关系，停用账号；已有的会话、他发出还没人接受的邀请马上失效。"""
    publisher = await lock_publisher(session, name)
    target = ("publisher", publisher.id)
    refused = AuditEvent("member.remove", owner.actor(), target, {"account_id": account_id})
    async with audit_denial(session, factory, refused):
        require_active_publisher(owner)
        member = await session.get(PublisherMemberTable, account_id)
        account = await lock_account(session, account_id)
        if member is None or account is None or member.publisher_id != publisher.id:
            raise member_not_found()
        if member.role == MemberRole.OWNER and not await _has_other_owner(session, member):
            raise last_owner()
    await session.delete(member)
    account.status = ActiveStatus.DISABLED.value
    await delete_account_sessions(session, account_id)
    summary = {
        "account_id": account_id,
        "email": account.email,
        "role": member.role,
        "cancelled_invitations": await cancel_invitations_by(session, account_id),
    }
    record(session, AuditEvent("member.remove", owner.actor(), target, summary))


async def _has_other_owner(session: AsyncSession, member: PublisherMemberTable) -> bool:
    """别的负责人里至少还有一个能登录的：停用了的不算。"""
    other = exists().where(
        PublisherMemberTable.publisher_id == member.publisher_id,
        PublisherMemberTable.account_id != member.account_id,
        PublisherMemberTable.role == MemberRole.OWNER.value,
        StoreAccountTable.id == PublisherMemberTable.account_id,
        StoreAccountTable.status == ActiveStatus.ACTIVE.value,
    )
    return bool(await session.scalar(select(other)))
