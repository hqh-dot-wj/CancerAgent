"""连续失败的计数和锁定（docs/design/store-v1.md 4.2）。

登录、换绑两步验证、要验证码的重置链接共用账号上的一个计数：换个入口也不能多猜几次。
调用前要锁住账号行（rows.py）。
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.errors import TOTP_REQUIRED
from app.accounts.tables import StoreAccountTable
from app.audit import AuditEvent, record_detached
from app.config import StoreSettings
from app.enums import AuditOutcome
from app.errors import StoreError


def is_locked(account: StoreAccountTable, now: datetime) -> bool:
    return account.locked_until is not None and account.locked_until > now


def add_failure(account: StoreAccountTable, settings: StoreSettings, now: datetime) -> None:
    """到了上限就锁定，计数归零：锁定到期以后重新数。"""
    account.failed_logins += 1
    if account.failed_logins >= settings.login_max_failures:
        account.failed_logins = 0
        account.locked_until = now + timedelta(seconds=settings.login_lockout_seconds)


def reset_failures(account: StoreAccountTable) -> None:
    account.failed_logins = 0
    account.locked_until = None


async def keep_failure(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    event: AuditEvent,
    error: StoreError,
) -> StoreError:
    """抛 error 之前调用：先提交，计数才不会随着请求的事务回滚丢掉；再另开事务记审计。"""
    await session.commit()
    if error.code != TOTP_REQUIRED:
        await record_detached(factory, event, outcome=AuditOutcome.FAILED, error_code=error.code)
    return error
