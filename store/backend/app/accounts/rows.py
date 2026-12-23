"""账号的行：加锁、新建，以及一个邮箱还能不能邀请（docs/design/store-v1.md 4.2、4.3）。

改密码、失败计数、两步验证和状态之前都要先锁住账号行。populate_existing：守卫可能已经读过这一行，
等到锁以后要看新的值。
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.tables import StoreAccountTable
from app.enums import AccountKind, StaffRole
from app.publishers.tables import PublisherMemberTable


async def lock_account(session: AsyncSession, account_id: str) -> StoreAccountTable | None:
    return await _lock(session, StoreAccountTable.id == account_id)


async def lock_account_by_email(session: AsyncSession, email: str) -> StoreAccountTable | None:
    return await _lock(session, StoreAccountTable.email == email)


async def _lock(session: AsyncSession, match: ColumnElement[bool]) -> StoreAccountTable | None:
    stmt = select(StoreAccountTable).where(match).with_for_update()
    return await session.scalar(stmt, execution_options={"populate_existing": True})


async def insert_account(
    session: AsyncSession,
    *,
    email: str,
    display_name: str,
    staff_role: StaffRole | None = None,
    password_hash: str | None = None,
) -> StoreAccountTable | None:
    """有 staff_role 的是仓库人员，没有的是发布者。邮箱已经有账号时返回空，两边同时建也一样。"""
    kind = AccountKind.PUBLISHER if staff_role is None else AccountKind.STAFF
    stmt = (
        insert(StoreAccountTable)
        .values(
            email=email,
            display_name=display_name,
            kind=kind.value,
            staff_role=staff_role.value if staff_role is not None else None,
            password_hash=password_hash,
        )
        .on_conflict_do_nothing(index_elements=[StoreAccountTable.email])
        .returning(StoreAccountTable)
    )
    return await session.scalar(stmt)


async def is_invitable(session: AsyncSession, account: StoreAccountTable) -> bool:
    """已有的账号能不能用原来的邮箱重新邀请：发布者账号，现在不属于哪个发布者（被移除过）。

    管理员停用的不行，要先由管理员启用：负责人不能靠「移除再邀请」把它恢复。
    """
    if account.kind != AccountKind.PUBLISHER or account.disabled_by_staff:
        return False
    return await session.get(PublisherMemberTable, account.id) is None


async def is_email_free(session: AsyncSession, email: str) -> bool:
    """能不能邀请这个邮箱；接受邀请时还会锁住账号再查一次。"""
    account = await session.scalar(
        select(StoreAccountTable).where(StoreAccountTable.email == email)
    )
    return account is None or await is_invitable(session, account)
