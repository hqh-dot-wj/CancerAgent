"""两步验证：绑定、换绑，以及登录和重置密码时验一次验证码（docs/design/store-v1.md 4.2）。

- 密钥用 SecretBox 加密存，AAD 是账号 ID；
- 新密钥先放在 totp_pending_enc，用它的验证码确认以后才换过来，中途放弃不影响旧的。
  登录以后绑定的放在账号上，用链接绑定的放在链接上，两边不能互相确认；
- 用过的时间步记在 totp_last_step，同一个验证码不能用第二次。

改账号的函数都要在账号的行锁里调用（rows.py）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.deps import CurrentAccount
from app.accounts.errors import (
    login_locked,
    password_invalid,
    totp_invalid,
    totp_required,
    totp_setup_not_started,
    unauthenticated,
)
from app.accounts.lockout import add_failure, is_locked, keep_failure, reset_failures
from app.accounts.passwords import verify_password
from app.accounts.rows import lock_account
from app.accounts.schemas import TotpSecretOut, TotpStartRequest
from app.accounts.tables import AccountLinkTable, StoreAccountTable
from app.accounts.totp import match_step, new_secret, provisioning_uri
from app.audit import AuditEvent, record
from app.config import StoreSettings
from app.crypto import SecretBox
from app.errors import StoreError
from app.ids import utcnow

TOTP_ACTION = "auth.totp"


def _box(settings: StoreSettings) -> SecretBox:
    return SecretBox(settings.session_secret_key.get_secret_value())


def verify_code(
    account: StoreAccountTable, code: str | None, settings: StoreSettings, now: datetime
) -> StoreError | None:
    """验现在绑定的验证码，对了就记下时间步；不对的算一次失败。"""
    if account.totp_secret_enc is None or code is None:
        return totp_required()
    secret = _box(settings).open(account.totp_secret_enc, aad=account.id)
    step = match_step(secret, code, now=now, last_step=account.totp_last_step)
    if step is None:
        add_failure(account, settings, now)
        return totp_invalid()
    account.totp_last_step = step
    return None


def begin_binding(
    account: StoreAccountTable,
    settings: StoreSettings,
    *,
    link: AccountLinkTable | None = None,
) -> TotpSecretOut:
    secret = new_secret()
    holder = link or account
    holder.totp_pending_enc = _box(settings).seal(secret, aad=account.id)
    uri = provisioning_uri(secret, email=account.email, issuer=settings.totp_issuer)
    return TotpSecretOut(secret=secret, otpauth_uri=uri)


def finish_binding(
    account: StoreAccountTable,
    code: str | None,
    settings: StoreSettings,
    now: datetime,
    *,
    link: AccountLinkTable | None = None,
) -> StoreError | None:
    """新密钥的验证码对了才换过来。旧密钥用过的时间步和新密钥无关，不拿来比。"""
    holder = link or account
    sealed = holder.totp_pending_enc
    if sealed is None:
        return totp_setup_not_started()
    if code is None:
        return totp_required()
    step = match_step(_box(settings).open(sealed, aad=account.id), code, now=now)
    if step is None:
        return totp_invalid()
    holder.totp_pending_enc = None
    clear_totp(account)
    account.totp_secret_enc = sealed
    account.totp_last_step = step
    return None


def clear_totp(account: StoreAccountTable) -> None:
    """没确认完的新密钥也不留。"""
    account.totp_secret_enc = None
    account.totp_pending_enc = None
    account.totp_last_step = None


async def start(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    account: CurrentAccount,
    *,
    body: TotpStartRequest,
    settings: StoreSettings,
) -> TotpSecretOut:
    """拿到会话的人不一定是本人，所以要再验一次密码；换绑还要验现在的验证码。"""
    now = utcnow()
    row = await _lock_own(session, account)
    error = await _reverify(row, body, settings, now)
    if error is not None:
        event = AuditEvent(TOTP_ACTION, account.actor(), ("account", account.id))
        raise await keep_failure(session, factory, event, error)
    reset_failures(row)
    return begin_binding(row, settings)


async def _lock_own(session: AsyncSession, account: CurrentAccount) -> StoreAccountTable:
    row = await lock_account(session, account.id)
    if row is None:
        raise unauthenticated()
    return row


async def _reverify(
    row: StoreAccountTable, body: TotpStartRequest, settings: StoreSettings, now: datetime
) -> StoreError | None:
    if is_locked(row, now):
        return login_locked()
    if not await verify_password(row.password_hash, body.password.get_secret_value()):
        add_failure(row, settings, now)
        return password_invalid()
    if row.totp_secret_enc is None:
        return None
    return verify_code(row, body.totp_code, settings, now)


async def confirm(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    account: CurrentAccount,
    *,
    code: str,
    settings: StoreSettings,
) -> None:
    row = await _lock_own(session, account)
    summary = {"rebound": row.totp_secret_enc is not None}
    event = AuditEvent(TOTP_ACTION, account.actor(), ("account", account.id), summary)
    error = finish_binding(row, code, settings, utcnow())
    if error is not None:
        raise await keep_failure(session, factory, event, error)
    record(session, event)
