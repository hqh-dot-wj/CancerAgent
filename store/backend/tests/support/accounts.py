"""直接往库里建账号、发布者和会话，不走登录接口。"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.sessions import create_session
from app.accounts.tables import StoreAccountTable
from app.config import StoreSettings
from app.enums import (
    AccountKind,
    ActiveStatus,
    MemberRole,
    NamespaceStatus,
    StaffRole,
)
from app.ids import new_id, utcnow
from app.publishers.tables import NamespaceTable, PublisherMemberTable, PublisherTable

# 只为了让「绑定过 TOTP」成立，不能拿来登录
FAKE_TOTP_SECRET = "v1:test-secret-value-01"
CLAIM_TTL = timedelta(days=7)


async def add_staff(
    session: AsyncSession, role: StaffRole = StaffRole.REVIEWER, *, totp: bool = True
) -> StoreAccountTable:
    account = StoreAccountTable(
        email=f"{new_id('staff')}@store.test",
        display_name="仓库管理员" if role is StaffRole.ADMIN else "审核员",
        kind=AccountKind.STAFF.value,
        staff_role=role.value,
        totp_secret_enc=FAKE_TOTP_SECRET if totp else None,
    )
    session.add(account)
    await session.flush()
    return account


async def add_publisher(
    session: AsyncSession,
    name: str = "example",
    *,
    namespaces: tuple[str, ...] = ("com.example",),
    status: ActiveStatus = ActiveStatus.ACTIVE,
) -> PublisherTable:
    """发布者和它已认证的命名空间。"""
    now = utcnow()
    publisher = PublisherTable(
        name=name, display_name=f"{name} 科技", status=status.value, created_by="acc_test"
    )
    session.add(publisher)
    await session.flush()
    session.add_all(
        NamespaceTable(
            name=namespace,
            publisher_id=publisher.id,
            status=NamespaceStatus.VERIFIED.value,
            token="test-token",
            claimed_by="acc_test",
            expires_at=now + CLAIM_TTL,
            verified_at=now,
        )
        for namespace in namespaces
    )
    await session.flush()
    return publisher


async def add_member(
    session: AsyncSession, publisher: PublisherTable, role: MemberRole = MemberRole.OWNER
) -> StoreAccountTable:
    account = StoreAccountTable(
        email=f"{new_id('member')}@{publisher.name}.test",
        display_name=f"{publisher.name} 的{'负责人' if role is MemberRole.OWNER else '成员'}",
        kind=AccountKind.PUBLISHER.value,
    )
    session.add(account)
    await session.flush()
    session.add(
        PublisherMemberTable(account_id=account.id, publisher_id=publisher.id, role=role.value)
    )
    await session.flush()
    return account


async def session_token(
    session: AsyncSession, account: StoreAccountTable, settings: StoreSettings
) -> str:
    return await create_session(session, account.id, settings, now=utcnow())
