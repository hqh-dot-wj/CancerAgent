"""账号管理：后台的列表、停用、启用，运维命令建账号、生成链接（docs/design/store-v1.md 4.2）。"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import ColumnElement, Row, Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.deps import CurrentAccount
from app.accounts.errors import account_not_found, cannot_disable_self, email_taken, last_admin
from app.accounts.links import IssuedLink, issue_link
from app.accounts.rows import insert_account, lock_account, lock_account_by_email
from app.accounts.schemas import AccountOut, MyPublisherOut
from app.accounts.sessions import delete_account_sessions
from app.accounts.tables import StoreAccountTable
from app.audit import SYSTEM_ACTOR, AuditEvent, audit_denial, record
from app.config import StoreSettings
from app.enums import AccountKind, ActiveStatus, MemberRole, StaffRole
from app.pagination import CursorPage, decode_time_cursor, keyset_after, make_page
from app.publishers.rows import cancel_invitations_by
from app.publishers.tables import PublisherMemberTable, PublisherTable

type AccountRow = Row[StoreAccountTable, PublisherTable, str]


@dataclass(frozen=True, slots=True)
class AccountFilter:
    q: str | None = None
    kind: AccountKind | None = None
    status: ActiveStatus | None = None

    def conditions(self) -> list[ColumnElement[bool]]:
        found: list[ColumnElement[bool]] = []
        if self.q:
            email = StoreAccountTable.email.icontains(self.q, autoescape=True)
            name = StoreAccountTable.display_name.icontains(self.q, autoescape=True)
            found.append(or_(email, name))
        if self.kind is not None:
            found.append(StoreAccountTable.kind == self.kind.value)
        if self.status is not None:
            found.append(StoreAccountTable.status == self.status.value)
        return found


def _accounts() -> Select[StoreAccountTable, PublisherTable, str]:
    """账号和它所属的发布者，一次查完。没有成员关系的账号，后两列是空的。"""
    member = PublisherMemberTable
    return (
        select(StoreAccountTable, PublisherTable, member.role)
        .outerjoin(member, member.account_id == StoreAccountTable.id)
        .outerjoin(PublisherTable, PublisherTable.id == member.publisher_id)
    )


def _account_out(row: AccountRow) -> AccountOut:
    account, publisher, role = row
    mine = None
    if publisher is not None:
        mine = MyPublisherOut(
            name=publisher.name,
            display_name=publisher.display_name,
            status=ActiveStatus(publisher.status),
            role=MemberRole(role),
        )
    return AccountOut(
        id=account.id,
        email=account.email,
        display_name=account.display_name,
        kind=AccountKind(account.kind),
        staff_role=StaffRole(account.staff_role) if account.staff_role else None,
        status=ActiveStatus(account.status),
        totp_enabled=account.totp_secret_enc is not None,
        publisher=mine,
        created_at=account.created_at,
    )


async def list_page(
    session: AsyncSession, where: AccountFilter, *, cursor: str | None, limit: int
) -> CursorPage[AccountOut]:
    """新建的在前。"""
    conditions = where.conditions()
    counting = select(func.count()).select_from(StoreAccountTable).where(*conditions)
    order = (StoreAccountTable.created_at, StoreAccountTable.id)
    stmt = _accounts().where(*conditions).order_by(*(column.desc() for column in order))
    if cursor is not None:
        stmt = stmt.where(keyset_after(order, decode_time_cursor(cursor)))
    return make_page(
        (await session.execute(stmt.limit(limit + 1))).all(),
        limit,
        await session.scalar(counting) or 0,
        cursor_of=lambda row: (row[0].created_at.isoformat(), row[0].id),
        view=_account_out,
    )


async def _read_out(session: AsyncSession, account_id: str) -> AccountOut:
    row = (await session.execute(_accounts().where(StoreAccountTable.id == account_id))).one()
    return _account_out(row)


async def _lock_active_admins(session: AsyncSession) -> set[str]:
    """按 ID 的顺序锁：两个管理员同时停用对方时，后来的看得到前一个的结果，也不会互相等死。"""
    stmt = (
        select(StoreAccountTable.id)
        .where(
            StoreAccountTable.staff_role == StaffRole.ADMIN.value,
            StoreAccountTable.status == ActiveStatus.ACTIVE.value,
        )
        .order_by(StoreAccountTable.id)
        .with_for_update()
    )
    return set(await session.scalars(stmt))


async def disable(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    admin: CurrentAccount,
    account_id: str,
) -> AccountOut:
    """停用以后登录不了，已有的会话、他发出还没人接受的邀请马上失效。

    被负责人移除的账号本来就停用着，也可以再停用一次：记下是管理员的决定，负责人就不能重新邀请了。
    """
    admins = await _lock_active_admins(session)
    account = await lock_account(session, account_id)
    if account is None:
        raise account_not_found()
    target = ("account", account.id)
    async with audit_denial(session, factory, AuditEvent("account.disable", admin.actor(), target)):
        if account.id == admin.id:
            raise cannot_disable_self()
        if admins == {account.id}:
            raise last_admin()
    if not account.disabled_by_staff:
        account.status = ActiveStatus.DISABLED.value
        account.disabled_by_staff = True
        await delete_account_sessions(session, account.id)
        summary = {"cancelled_invitations": await cancel_invitations_by(session, account.id)}
        record(session, AuditEvent("account.disable", admin.actor(), target, summary))
    return await _read_out(session, account.id)


async def enable(session: AsyncSession, admin: CurrentAccount, account_id: str) -> AccountOut:
    account = await lock_account(session, account_id)
    if account is None:
        raise account_not_found()
    if account.status == ActiveStatus.DISABLED:
        account.status = ActiveStatus.ACTIVE.value
        account.disabled_by_staff = False
        record(session, AuditEvent("account.enable", admin.actor(), ("account", account.id)))
    return await _read_out(session, account.id)


async def create_staff(
    session: AsyncSession,
    settings: StoreSettings,
    *,
    email: str,
    display_name: str,
    role: StaffRole,
) -> IssuedLink:
    """运维命令用。打开链接设密码、绑定两步验证以后才能登录。"""
    account = await insert_account(session, email=email, display_name=display_name, staff_role=role)
    if account is None:
        raise email_taken()
    target = ("account", account.id)
    summary = {"email": email, "role": role.value}
    record(session, AuditEvent("account.create", SYSTEM_ACTOR, target, summary))
    return await _issue(session, account, settings)


async def reset_link(
    session: AsyncSession, settings: StoreSettings, *, email: str, resets_totp: bool = False
) -> IssuedLink:
    """运维命令用：仓库人员、发布者的账号都可以。以前没用过的链接作废。

    resets_totp 给验证器丢了的人用：单凭链接就能进账号，所以不开放成接口。
    """
    account = await lock_account_by_email(session, email)
    if account is None:
        raise account_not_found()
    return await _issue(session, account, settings, resets_totp=resets_totp)


async def _issue(
    session: AsyncSession,
    account: StoreAccountTable,
    settings: StoreSettings,
    *,
    resets_totp: bool = False,
) -> IssuedLink:
    link = await issue_link(session, account, settings, resets_totp=resets_totp)
    target = ("account", account.id)
    summary = {"purpose": link.purpose.value, "resets_totp": link.resets_totp}
    record(session, AuditEvent("account.link", SYSTEM_ACTOR, target, summary))
    return link
