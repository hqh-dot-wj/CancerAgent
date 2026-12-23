"""设置密码、重置密码的一次性链接（docs/design/store-v1.md 4.2）。

- 链接由运维命令生成，一个账号只有最新的一个有效；库里只存令牌的哈希；
- 不存在、过期、用过，或者账号停用了，一律 404 LINK_INVALID；
- 仓库人员第一次打开时顺便绑定两步验证；绑定过的账号要带验证码，只捡到链接的人改不了密码；
- 验证器丢了的，由运维命令签发带 resets_totp 的链接：设好新密码时旧的两步验证才作废，
  仓库人员同时绑定新的。在那之前账号不变，登录、换绑照样要旧的验证码。

改链接之前都先锁账号行：同一个链接同时提交两次，只有一次成功。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.errors import link_invalid, login_locked, totp_setup_not_allowed
from app.accounts.lockout import is_locked, keep_failure, reset_failures
from app.accounts.passwords import hash_password
from app.accounts.rows import lock_account
from app.accounts.schemas import AccountLinkAccept, AccountLinkOut, LinkTotp, TotpSecretOut
from app.accounts.sessions import delete_account_sessions
from app.accounts.tables import AccountLinkTable, StoreAccountTable
from app.accounts.two_factor import (
    TOTP_ACTION,
    begin_binding,
    clear_totp,
    finish_binding,
    verify_code,
)
from app.audit import Actor, AuditEvent, audit_denial, record
from app.config import StoreSettings
from app.crypto import new_token, token_hash
from app.enums import AccountKind, ActiveStatus, LinkPurpose
from app.errors import StoreError
from app.ids import utcnow


@dataclass(frozen=True, slots=True)
class IssuedLink:
    """url 里有令牌，只在生成时出现一次。账号停用着的，启用以后链接才能用。"""

    url: str
    purpose: LinkPurpose
    resets_totp: bool
    expires_at: datetime
    account_disabled: bool


def web_url(settings: StoreSettings, section: str, token: str) -> str:
    """store-web 上的链接：设置密码是 /links/{token}，邀请是 /invitations/{token}。"""
    return f"{settings.web_base_url.rstrip('/')}/{section}/{token}"


async def drop_unused_links(session: AsyncSession, account_id: str) -> None:
    """没用过的链接作废。调用前要锁住账号行。"""
    await session.execute(
        delete(AccountLinkTable).where(
            AccountLinkTable.account_id == account_id, AccountLinkTable.used_at.is_(None)
        )
    )


async def issue_link(
    session: AsyncSession,
    account: StoreAccountTable,
    settings: StoreSettings,
    *,
    resets_totp: bool = False,
) -> IssuedLink:
    """调用前要锁住账号行。以前没用过的链接一并作废。"""
    purpose = LinkPurpose.SETUP if account.password_hash is None else LinkPurpose.RESET
    now = utcnow()
    token = new_token()
    link = AccountLinkTable(
        token_hash=token_hash(token),
        account_id=account.id,
        purpose=purpose.value,
        resets_totp=resets_totp,
        created_at=now,
        expires_at=now + timedelta(days=settings.link_ttl_days),
    )
    await drop_unused_links(session, account.id)
    session.add(link)
    return IssuedLink(
        url=web_url(settings, "links", token),
        purpose=purpose,
        resets_totp=resets_totp,
        expires_at=link.expires_at,
        account_disabled=account.status != ActiveStatus.ACTIVE,
    )


def _is_usable(link: AccountLinkTable, account: StoreAccountTable, now: datetime) -> bool:
    return link.used_at is None and link.expires_at > now and account.status == ActiveStatus.ACTIVE


def _totp_step(link: AccountLinkTable, account: StoreAccountTable) -> LinkTotp:
    if account.totp_secret_enc is not None and not link.resets_totp:
        return LinkTotp.VERIFY
    return LinkTotp.SETUP if account.kind == AccountKind.STAFF else LinkTotp.NONE


async def read_link(session: AsyncSession, token: str) -> AccountLinkOut:
    stmt = (
        select(AccountLinkTable, StoreAccountTable)
        .join(StoreAccountTable, StoreAccountTable.id == AccountLinkTable.account_id)
        .where(AccountLinkTable.token_hash == token_hash(token))
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None or not _is_usable(row[0], row[1], utcnow()):
        raise link_invalid()
    link, account = row
    return AccountLinkOut(
        email=account.email,
        display_name=account.display_name,
        purpose=LinkPurpose(link.purpose),
        totp=_totp_step(link, account),
        expires_at=link.expires_at,
    )


async def _lock_link(
    session: AsyncSession, token: str, now: datetime
) -> tuple[AccountLinkTable, StoreAccountTable]:
    digest = token_hash(token)
    find_owner = select(AccountLinkTable.account_id).where(AccountLinkTable.token_hash == digest)
    account_id = await session.scalar(find_owner)
    if account_id is None:
        raise link_invalid()
    account = await lock_account(session, account_id)
    # 等锁的时候链接可能用掉了、作废了，锁到以后再读
    link = await session.get(AccountLinkTable, digest)
    if account is None or link is None or not _is_usable(link, account, now):
        raise link_invalid()
    return link, account


async def start_link_binding(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    token: str,
    *,
    settings: StoreSettings,
    ip: str,
) -> TotpSecretOut:
    """给仓库人员用：还没绑定，或者链接会重置两步验证。其余的不能靠链接绕开现在的验证码。"""
    link, account = await _lock_link(session, token, utcnow())
    actor = Actor(account_id=account.id, email=account.email, ip=ip)
    async with audit_denial(
        session, factory, AuditEvent(TOTP_ACTION, actor, ("account", account.id))
    ):
        if _totp_step(link, account) is not LinkTotp.SETUP:
            raise totp_setup_not_allowed()
    return begin_binding(account, settings, link=link)


async def redeem_link(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    token: str,
    *,
    body: AccountLinkAccept,
    settings: StoreSettings,
    ip: str,
) -> None:
    """设密码，链接标成用过，已有的会话全部失效。换了密码，登录失败的锁定也清掉。"""
    now = utcnow()
    link, account = await _lock_link(session, token, now)
    actor = Actor(account_id=account.id, email=account.email, ip=ip)
    target = ("account", account.id)
    summary = {"purpose": link.purpose, "resets_totp": link.resets_totp}
    event = AuditEvent("account.password", actor, target, summary)
    step = _totp_step(link, account)
    rebound = account.totp_secret_enc is not None
    error = _settle_totp(link, account, step, body.totp_code, settings=settings, now=now)
    if error is not None:
        raise await keep_failure(session, factory, event, error)
    account.password_hash = await hash_password(body.password.get_secret_value())
    reset_failures(account)
    link.used_at = now
    await delete_account_sessions(session, account.id)
    record(session, event)
    if step is LinkTotp.SETUP:
        record(session, AuditEvent(TOTP_ACTION, actor, target, {"rebound": rebound}))


def _settle_totp(
    link: AccountLinkTable,
    account: StoreAccountTable,
    step: LinkTotp,
    code: str | None,
    *,
    settings: StoreSettings,
    now: datetime,
) -> StoreError | None:
    """验证码不对时返回错误，绑定的密钥不动：出错以后调用方会提交，好让失败的计数落库。"""
    if step is LinkTotp.NONE:
        clear_totp(account)
        return None
    if step is LinkTotp.SETUP:
        return finish_binding(account, code, settings, now, link=link)
    return login_locked() if is_locked(account, now) else verify_code(account, code, settings, now)
