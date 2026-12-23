"""打开和接受发布者的邀请（docs/design/store-v1.md 4.2）。发邀请在 publishers/invitations.py。

接受以后建一个发布者账号。被移除过的账号可以用原来的邮箱回来：重新启用，换新密码，两步验证要重新绑，
以前的重置链接也不能再用；管理员停用的除外（rows.is_invitable）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.errors import email_taken, link_invalid
from app.accounts.links import drop_unused_links
from app.accounts.lockout import reset_failures
from app.accounts.passwords import hash_password
from app.accounts.rows import insert_account, is_invitable, lock_account_by_email
from app.accounts.schemas import InvitationAccept, InvitationInfoOut
from app.accounts.sessions import delete_account_sessions
from app.accounts.tables import StoreAccountTable
from app.accounts.two_factor import clear_totp
from app.audit import Actor, AuditEvent, audit_denial, record
from app.crypto import token_hash
from app.enums import ActiveStatus, MemberRole
from app.ids import utcnow
from app.publishers.errors import publisher_disabled
from app.publishers.rows import lock_publisher_by_id
from app.publishers.tables import (
    PublisherInvitationTable,
    PublisherMemberTable,
    PublisherTable,
)
from app.schemas import PublisherRef

JOIN_ACTION = "member.join"


def _is_open(invitation: PublisherInvitationTable, now: datetime) -> bool:
    return invitation.accepted_at is None and invitation.expires_at > now


async def read_invitation(session: AsyncSession, token: str) -> InvitationInfoOut:
    stmt = (
        select(PublisherInvitationTable, PublisherTable)
        .join(PublisherTable, PublisherTable.id == PublisherInvitationTable.publisher_id)
        .where(PublisherInvitationTable.token_hash == token_hash(token))
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None or not _is_open(row[0], utcnow()):
        raise link_invalid()
    invitation, publisher = row
    return InvitationInfoOut(
        publisher=PublisherRef(name=publisher.name, display_name=publisher.display_name),
        email=invitation.email,
        role=MemberRole(invitation.role),
        expires_at=invitation.expires_at,
    )


async def _lock_invitation(
    session: AsyncSession, token: str, now: datetime
) -> tuple[PublisherInvitationTable, PublisherTable]:
    """同一个邀请同时接受两次：后来的等到锁时，邀请已经用掉了。"""
    match = PublisherInvitationTable.token_hash == token_hash(token)
    find_owner = select(PublisherInvitationTable.publisher_id).where(match)
    publisher_id = await session.scalar(find_owner)
    if publisher_id is None:
        raise link_invalid()
    publisher = await lock_publisher_by_id(session, publisher_id)
    # 停用邀请人时会删掉他的邀请，不锁发布者：这里锁住这一行，两边才有先后
    stmt = select(PublisherInvitationTable).where(match).with_for_update()
    invitation = await session.scalar(stmt)
    if invitation is None or not _is_open(invitation, now):
        raise link_invalid()
    return invitation, publisher


async def join_publisher(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    token: str,
    *,
    body: InvitationAccept,
    ip: str,
) -> None:
    now = utcnow()
    invitation, publisher = await _lock_invitation(session, token, now)
    target = ("publisher", publisher.id)
    summary = {"invitation_id": invitation.id, "role": invitation.role}
    refused = AuditEvent(JOIN_ACTION, Actor(None, invitation.email, ip), target, summary)
    async with audit_denial(session, factory, refused):
        if publisher.status != ActiveStatus.ACTIVE:
            raise publisher_disabled()
        account = await _take_account(session, invitation.email, body)
    invitation.accepted_at = now
    invitation.accepted_by = account.id
    session.add(
        PublisherMemberTable(
            account_id=account.id, publisher_id=publisher.id, role=invitation.role, created_at=now
        )
    )
    record(session, AuditEvent(JOIN_ACTION, Actor(account.id, account.email, ip), target, summary))


async def _take_account(
    session: AsyncSession, email: str, body: InvitationAccept
) -> StoreAccountTable:
    """新建账号，或者接着用被移除过的。其余一律 409 EMAIL_TAKEN，账号被管理员停用了也看不出来。"""
    account = await lock_account_by_email(session, email)
    if account is not None and not await is_invitable(session, account):
        raise email_taken()
    password_hash = await hash_password(body.password.get_secret_value())
    if account is not None:
        await _revive(session, account, display_name=body.display_name, password_hash=password_hash)
        return account
    created = await insert_account(
        session, email=email, display_name=body.display_name, password_hash=password_hash
    )
    if created is None:
        raise email_taken()
    return created


async def _revive(
    session: AsyncSession, account: StoreAccountTable, *, display_name: str, password_hash: str
) -> None:
    account.status = ActiveStatus.ACTIVE.value
    account.display_name = display_name
    account.password_hash = password_hash
    clear_totp(account)
    reset_failures(account)
    await drop_unused_links(session, account.id)
    await delete_account_sessions(session, account.id)
