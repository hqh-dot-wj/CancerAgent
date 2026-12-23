"""登录和权限的守卫（docs/design/store-v1.md 4.2 的权限表）。

- Account：登录了就行；
- StaffAccount、AdminAccount：仓库人员、仓库管理员；
- MemberAccount、OwnerAccount：路径里的 {name} 是自己的发布者。不是自己的 404，成员管不了的 403；
- OwnerOrAdmin：{name} 的 owner，或者仓库管理员。

被拒绝的记一条审计（独立事务）。发布者停用后成员照样能登录、能看，改不了东西：要写的接口另查发布者
的状态（publishers/access.py 的 require_active_publisher）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.errors import unauthenticated
from app.accounts.sessions import resolve_session
from app.accounts.tables import StoreAccountTable
from app.audit import TARGET_ID_MAX_LENGTH, Actor, AuditEvent, record_detached
from app.deps import SessionDep, app_settings, client_ip, session_factory
from app.enums import AccountKind, AuditOutcome, MemberRole, StaffRole
from app.errors import StoreError, forbidden
from app.ids import utcnow
from app.publishers.errors import publisher_not_found
from app.publishers.tables import PublisherMemberTable, PublisherTable


@dataclass(frozen=True, slots=True)
class Membership:
    publisher_id: str
    publisher_name: str
    publisher_display_name: str
    publisher_status: str
    role: MemberRole


@dataclass(frozen=True, slots=True)
class CurrentAccount:
    id: str
    email: str
    display_name: str
    kind: AccountKind
    staff_role: StaffRole | None
    totp_enabled: bool
    membership: Membership | None
    ip: str

    @property
    def is_staff(self) -> bool:
        return self.kind is AccountKind.STAFF

    @property
    def is_admin(self) -> bool:
        return self.staff_role is StaffRole.ADMIN

    def actor(self) -> Actor:
        return Actor(account_id=self.id, email=self.email, ip=self.ip)

    def is_member_of(self, publisher_id: str) -> bool:
        return self.membership is not None and self.membership.publisher_id == publisher_id


async def load_membership(session: AsyncSession, account_id: str) -> Membership | None:
    stmt = (
        select(PublisherTable, PublisherMemberTable.role)
        .join(PublisherMemberTable, PublisherMemberTable.publisher_id == PublisherTable.id)
        .where(PublisherMemberTable.account_id == account_id)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    publisher, role = row
    return Membership(
        publisher_id=publisher.id,
        publisher_name=publisher.name,
        publisher_display_name=publisher.display_name,
        publisher_status=publisher.status,
        role=MemberRole(role),
    )


async def load_current(session: AsyncSession, row: StoreAccountTable, ip: str) -> CurrentAccount:
    kind = AccountKind(row.kind)
    is_publisher = kind is AccountKind.PUBLISHER
    return CurrentAccount(
        id=row.id,
        email=row.email,
        display_name=row.display_name,
        kind=kind,
        staff_role=StaffRole(row.staff_role) if row.staff_role is not None else None,
        totp_enabled=row.totp_secret_enc is not None,
        membership=await load_membership(session, row.id) if is_publisher else None,
        ip=ip,
    )


async def _resolve_account(request: Request) -> StoreAccountTable | None:
    """Cookie 对应的账号，单独用一个事务。

    最后活动时间要写会话那一行，锁不能留到请求结束：两个管理员同时停用对方时，各自锁着自己的会话，
    又要删对方的，就互相等死了。
    """
    settings = app_settings(request)
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        return None
    async with session_factory(request)() as session, session.begin():
        return await resolve_session(session, token, settings, now=utcnow())


async def current_account(request: Request, session: SessionDep) -> CurrentAccount:
    row = await _resolve_account(request)
    if row is None:
        raise unauthenticated()
    account = await load_current(session, row, client_ip(request))
    if account.is_staff and not account.totp_enabled:
        # 登录时已经要求了；这里防的是重置 TOTP 之后还留着的会话
        raise unauthenticated()
    return account


Account = Annotated[CurrentAccount, Depends(current_account)]


async def deny_access(
    request: Request, session: AsyncSession, account: CurrentAccount, error: StoreError
) -> StoreError:
    """记下来，返回要抛的错误。

    先回滚请求的事务，还掉连接，再另开事务：一个请求占着两个连接的话，并发的拒绝会把连接池耗光。
    """
    target = ("route", f"{request.method} {request.url.path}"[:TARGET_ID_MAX_LENGTH])
    event = AuditEvent(action="access.denied", actor=account.actor(), target=target)
    await session.rollback()
    await record_detached(
        session_factory(request), event, outcome=AuditOutcome.DENIED, error_code=error.code
    )
    return error


async def staff_account(request: Request, session: SessionDep, account: Account) -> CurrentAccount:
    if not account.is_staff:
        raise await deny_access(request, session, account, forbidden())
    return account


async def admin_account(request: Request, session: SessionDep, account: Account) -> CurrentAccount:
    if not account.is_admin:
        raise await deny_access(request, session, account, forbidden())
    return account


async def member_account(
    name: str, request: Request, session: SessionDep, account: Account
) -> CurrentAccount:
    membership = account.membership
    if membership is None or membership.publisher_name != name:
        raise await deny_access(request, session, account, publisher_not_found())
    return account


async def owner_account(
    name: str, request: Request, session: SessionDep, account: Account
) -> CurrentAccount:
    await member_account(name, request, session, account)
    if account.membership is None or account.membership.role is not MemberRole.OWNER:
        raise await deny_access(request, session, account, forbidden())
    return account


async def owner_or_admin(
    name: str, request: Request, session: SessionDep, account: Account
) -> CurrentAccount:
    return account if account.is_admin else await owner_account(name, request, session, account)


StaffAccount = Annotated[CurrentAccount, Depends(staff_account)]
AdminAccount = Annotated[CurrentAccount, Depends(admin_account)]
MemberAccount = Annotated[CurrentAccount, Depends(member_account)]
OwnerAccount = Annotated[CurrentAccount, Depends(owner_account)]
OwnerOrAdmin = Annotated[CurrentAccount, Depends(owner_or_admin)]
