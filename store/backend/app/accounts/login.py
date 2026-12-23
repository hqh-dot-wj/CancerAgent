"""登录和退出（docs/design/store-v1.md 4.2）。

- 邮箱不存在、密码不对、锁定、停用，对外都是 401 LOGIN_FAILED，也都花一次校验密码的时间；真实原因
  只写进审计。
- 登录自己开事务，不用请求的事务：没登录成功也要提交失败次数；校验密码的几十毫秒里不占数据库连接，
  猛刷登录接口时别的接口还能用。
- 判断和计数在账号的行锁里做，并发的请求排队。锁定以后哪怕密码猜对了，也不会告诉对方。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.deps import CurrentAccount, load_current
from app.accounts.errors import (
    TOTP_REQUIRED,
    login_failed,
    login_rate_limited,
    totp_setup_required,
)
from app.accounts.lockout import add_failure, is_locked, reset_failures
from app.accounts.passwords import hash_password, needs_rehash, verify_password
from app.accounts.rows import lock_account_by_email
from app.accounts.schemas import LoginRequest, MeOut, MyPublisherOut
from app.accounts.sessions import create_session, delete_session
from app.accounts.tables import StoreAccountTable
from app.accounts.two_factor import verify_code
from app.audit import Actor, AuditEvent, StoreAuditEventTable, record, record_detached
from app.config import StoreSettings
from app.enums import AccountKind, ActiveStatus, AuditOutcome
from app.errors import StoreError
from app.ids import utcnow

LOGIN_ACTION = "auth.login"
IP_WINDOW = timedelta(minutes=1)


@dataclass(frozen=True, slots=True)
class LoginContext:
    factory: async_sessionmaker[AsyncSession]
    settings: StoreSettings
    ip: str


@dataclass(frozen=True, slots=True)
class SignedIn:
    """token 放进 Cookie。"""

    me: MeOut
    token: str


@dataclass(frozen=True, slots=True)
class _Attempt:
    """matched 是拿 password_hash 校验的结果。"""

    body: LoginRequest
    password_hash: str | None
    matched: bool
    now: datetime


@dataclass(frozen=True, slots=True)
class _Refusal:
    """error 给用户看，reason 是写进审计的真实原因。"""

    error: StoreError
    reason: str
    account_id: str | None = None


def me_out(account: CurrentAccount) -> MeOut:
    membership = account.membership
    publisher = None
    if membership is not None:
        publisher = MyPublisherOut(
            name=membership.publisher_name,
            display_name=membership.publisher_display_name,
            status=ActiveStatus(membership.publisher_status),
            role=membership.role,
        )
    return MeOut(
        id=account.id,
        email=account.email,
        display_name=account.display_name,
        kind=account.kind,
        staff_role=account.staff_role,
        totp_enabled=account.totp_enabled,
        publisher=publisher,
    )


async def sign_in(ctx: LoginContext, body: LoginRequest, *, old_token: str | None) -> SignedIn:
    """old_token 是请求带来的旧会话，登录成功后作废。"""
    now = utcnow()
    async with ctx.factory() as session:
        await _require_ip_budget(session, ctx, now)
        stmt = select(StoreAccountTable.password_hash).where(StoreAccountTable.email == body.email)
        password_hash = await session.scalar(stmt)
    matched = await verify_password(password_hash, body.password.get_secret_value())
    attempt = _Attempt(body, password_hash, matched, now)
    async with ctx.factory() as session, session.begin():
        result = await _authenticate(session, ctx.settings, attempt)
        if isinstance(result, StoreAccountTable):
            return await _open_session(session, ctx, result, attempt=attempt, old_token=old_token)
    await _audit_refusal(ctx, body.email, result)
    raise result.error


async def sign_out(session: AsyncSession, token: str | None) -> None:
    if token:
        await delete_session(session, token)


async def _require_ip_budget(session: AsyncSession, ctx: LoginContext, now: datetime) -> None:
    """按审计里这个 IP 最近一分钟的失败次数算。超过以后的请求不再记审计，免得刷满它。"""
    stmt = select(func.count()).where(
        StoreAuditEventTable.at > now - IP_WINDOW,
        StoreAuditEventTable.action == LOGIN_ACTION,
        StoreAuditEventTable.outcome == AuditOutcome.FAILED.value,
        StoreAuditEventTable.ip == ctx.ip,
    )
    if (await session.scalar(stmt) or 0) >= ctx.settings.login_ip_per_minute:
        raise login_rate_limited()


async def _authenticate(
    session: AsyncSession, settings: StoreSettings, attempt: _Attempt
) -> StoreAccountTable | _Refusal:
    account = await lock_account_by_email(session, attempt.body.email)
    if account is None:
        return _Refusal(login_failed(), "LOGIN_FAILED")
    if is_locked(account, attempt.now):
        return _Refusal(login_failed(), "LOGIN_LOCKED", account.id)
    if not await _is_password_right(account, attempt):
        add_failure(account, settings, attempt.now)
        return _Refusal(login_failed(), "LOGIN_FAILED", account.id)
    if account.status != ActiveStatus.ACTIVE:
        return _Refusal(login_failed(), "ACCOUNT_DISABLED", account.id)
    error = _second_factor_error(account, settings, attempt)
    return account if error is None else _Refusal(error, error.code, account.id)


async def _is_password_right(account: StoreAccountTable, attempt: _Attempt) -> bool:
    if account.password_hash == attempt.password_hash:
        return attempt.matched
    # 校验完到拿到锁之间换过密码：以新的为准
    return await verify_password(account.password_hash, attempt.body.password.get_secret_value())


def _second_factor_error(
    account: StoreAccountTable, settings: StoreSettings, attempt: _Attempt
) -> StoreError | None:
    if account.totp_secret_enc is None:
        return totp_setup_required() if account.kind == AccountKind.STAFF else None
    return verify_code(account, attempt.body.totp_code, settings, attempt.now)


async def _open_session(
    session: AsyncSession,
    ctx: LoginContext,
    account: StoreAccountTable,
    *,
    attempt: _Attempt,
    old_token: str | None,
) -> SignedIn:
    reset_failures(account)
    if account.password_hash is not None and needs_rehash(account.password_hash):
        account.password_hash = await hash_password(attempt.body.password.get_secret_value())
    await sign_out(session, old_token)
    token = await create_session(session, account.id, ctx.settings, now=attempt.now)
    current = await load_current(session, account, ctx.ip)
    record(session, AuditEvent(LOGIN_ACTION, current.actor(), ("account", account.id)))
    return SignedIn(me=me_out(current), token=token)


async def _audit_refusal(ctx: LoginContext, email: str, refusal: _Refusal) -> None:
    if refusal.reason == TOTP_REQUIRED:
        return
    actor = Actor(account_id=None, email=email, ip=ctx.ip)
    event = AuditEvent(LOGIN_ACTION, actor, ("account", refusal.account_id))
    await record_detached(
        ctx.factory, event, outcome=AuditOutcome.FAILED, error_code=refusal.reason
    )
