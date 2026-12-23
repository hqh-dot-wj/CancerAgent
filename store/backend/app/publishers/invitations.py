"""邀请成员、作废邀请（docs/design/store-v1.md 4.2）。打开和接受邀请在 accounts/invitations.py。

仓库管理员只能邀请负责人，日常的成员由负责人自己管。同一个邮箱重新邀请时，以前没接受的作废。
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.deps import CurrentAccount
from app.accounts.errors import email_taken, unauthenticated
from app.accounts.links import web_url
from app.accounts.rows import is_email_free, lock_account
from app.audit import AuditEvent, audit_denial, record
from app.config import StoreSettings
from app.crypto import new_token, token_hash
from app.enums import ActiveStatus, MemberRole
from app.ids import utcnow
from app.publishers.access import require_active_publisher
from app.publishers.errors import invitation_not_found, only_owner_invitable
from app.publishers.rows import lock_publisher
from app.publishers.schemas import InvitationCreate, InvitationCreatedOut
from app.publishers.tables import PublisherInvitationTable, PublisherTable


async def invite(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    account: CurrentAccount,
    name: str,
    *,
    body: InvitationCreate,
    settings: StoreSettings,
) -> InvitationCreatedOut:
    publisher = await lock_publisher(session, name)
    summary = {"email": body.email, "role": body.role.value}
    event = AuditEvent("member.invite", account.actor(), ("publisher", publisher.id), summary)
    async with audit_denial(session, factory, event):
        _require_inviter(account, body.role)
        return await add_invitation(session, account, publisher, body=body, settings=settings)


def _require_inviter(account: CurrentAccount, role: MemberRole) -> None:
    if not account.is_admin:
        require_active_publisher(account)
    elif role is not MemberRole.OWNER:
        raise only_owner_invitable()


async def _confirm_inviter(session: AsyncSession, account: CurrentAccount) -> None:
    """锁住邀请人的账号再确认一次：等锁的时候他可能被移除、停用了，不能再替他留下新的邀请。"""
    row = await lock_account(session, account.id)
    if row is None or row.status != ActiveStatus.ACTIVE:
        raise unauthenticated()


async def add_invitation(
    session: AsyncSession,
    account: CurrentAccount,
    publisher: PublisherTable,
    *,
    body: InvitationCreate,
    settings: StoreSettings,
) -> InvitationCreatedOut:
    """调用前要锁住发布者（或者它是刚建的）。"""
    await _confirm_inviter(session, account)
    if not await is_email_free(session, body.email):
        raise email_taken()
    now = utcnow()
    token = new_token()
    invitation = PublisherInvitationTable(
        publisher_id=publisher.id,
        email=body.email,
        role=body.role.value,
        token_hash=token_hash(token),
        created_by=account.id,
        created_at=now,
        expires_at=now + timedelta(days=settings.link_ttl_days),
    )
    await session.execute(
        delete(PublisherInvitationTable).where(
            PublisherInvitationTable.publisher_id == publisher.id,
            PublisherInvitationTable.email == body.email,
            PublisherInvitationTable.accepted_at.is_(None),
        )
    )
    session.add(invitation)
    await session.flush()
    summary = {"invitation_id": invitation.id, "email": body.email, "role": body.role.value}
    target = ("publisher", publisher.id)
    record(session, AuditEvent("member.invite", account.actor(), target, summary))
    return InvitationCreatedOut(
        id=invitation.id,
        email=body.email,
        role=body.role,
        created_at=now,
        expires_at=invitation.expires_at,
        url=web_url(settings, "invitations", token),
    )


async def uninvite(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    account: CurrentAccount,
    name: str,
    *,
    invitation_id: str,
) -> None:
    publisher = await lock_publisher(session, name)
    summary = {"invitation_id": invitation_id}
    event = AuditEvent("member.uninvite", account.actor(), ("publisher", publisher.id), summary)
    async with audit_denial(session, factory, event):
        if not account.is_admin:
            require_active_publisher(account)
        # 停用邀请人时会删掉他的邀请，不锁发布者：这里锁住这一行，两边才有先后
        invitation = await session.scalar(
            select(PublisherInvitationTable)
            .where(
                PublisherInvitationTable.id == invitation_id,
                PublisherInvitationTable.publisher_id == publisher.id,
                PublisherInvitationTable.accepted_at.is_(None),
            )
            .with_for_update()
        )
        if invitation is None:
            raise invitation_not_found()
    await session.delete(invitation)
    record(session, event)
