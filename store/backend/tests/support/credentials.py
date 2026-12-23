"""给测试账号设真的密码、绑真的两步验证，走登录接口时用。密码是明显的假值，密钥现生成。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pyotp
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.passwords import hash_password
from app.accounts.tables import StoreAccountTable, StoreSessionTable
from app.config import StoreSettings
from app.crypto import SecretBox

PASSWORD = "test-secret-value-01"
NEW_PASSWORD = "test-secret-value-02"
WRONG_PASSWORD = "test-secret-value-99"
# 服务端前后各容一个时间步，算「肯定不对的」要避得更开，免得测试中途跨过一步
NEARBY_STEPS = range(-3, 4)


async def give_password(account: StoreAccountTable, password: str = PASSWORD) -> None:
    """account 要还在会话里，提交时一起写库。"""
    account.password_hash = await hash_password(password)


def bind_totp(account: StoreAccountTable, settings: StoreSettings) -> str:
    """返回密钥，用 code_for 算验证码。"""
    secret = pyotp.random_base32()
    box = SecretBox(settings.session_secret_key.get_secret_value())
    account.totp_secret_enc = box.seal(secret, aad=account.id)
    return secret


def code_for(secret: str, offset: int = 0) -> str:
    """当前时间步的验证码；offset 是往后（往前）几步。"""
    totp = pyotp.TOTP(secret)
    return totp.at(datetime.now(tz=UTC) + timedelta(seconds=offset * totp.interval))


def wrong_code(secret: str) -> str:
    near = {code_for(secret, offset) for offset in NEARBY_STEPS}
    return next(code for code in ("000000", *map("{:06d}".format, range(1, 9))) if code not in near)


async def idle_for(db: async_sessionmaker[AsyncSession], idle: timedelta) -> None:
    """全部会话都这么久没动过了：下一个请求会更新最后活动时间。"""
    async with db() as session, session.begin():
        await session.execute(
            update(StoreSessionTable).values(last_seen_at=StoreSessionTable.last_seen_at - idle)
        )


async def reload_account(
    db: async_sessionmaker[AsyncSession], account_id: str
) -> StoreAccountTable:
    async with db() as session:
        account = await session.get(StoreAccountTable, account_id)
    assert account is not None
    return account
