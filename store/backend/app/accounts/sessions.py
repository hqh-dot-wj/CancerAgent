"""服务端会话（docs/design/store-v1.md 4.2）。

Cookie 里是随机令牌，库里只存它的 SHA-256。绝对 12 小时、空闲 2 小时过期；最后活动时间最多每分钟
写一次。停用账号、改密码、重置 TOTP 时删掉这个账号的全部会话。
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.tables import StoreAccountTable, StoreSessionTable
from app.config import StoreSettings
from app.crypto import new_token, token_hash
from app.enums import ActiveStatus

TOUCH_INTERVAL = timedelta(minutes=1)


async def create_session(
    session: AsyncSession, account_id: str, settings: StoreSettings, *, now: datetime
) -> str:
    """返回放进 Cookie 的令牌。"""
    token = new_token()
    session.add(
        StoreSessionTable(
            id_hash=token_hash(token),
            account_id=account_id,
            created_at=now,
            last_seen_at=now,
            expires_at=now + timedelta(seconds=settings.session_ttl_seconds),
        )
    )
    await session.flush()
    return token


async def resolve_session(
    session: AsyncSession, token: str, settings: StoreSettings, *, now: datetime
) -> StoreAccountTable | None:
    """令牌对应的账号；过期、账号停用时为空。"""
    digest = token_hash(token)
    idle_since = now - timedelta(seconds=settings.session_idle_seconds)
    stmt = (
        select(StoreAccountTable, StoreSessionTable.last_seen_at)
        .join(StoreSessionTable, StoreSessionTable.account_id == StoreAccountTable.id)
        .where(
            StoreSessionTable.id_hash == digest,
            StoreSessionTable.expires_at > now,
            StoreSessionTable.last_seen_at > idle_since,
            StoreAccountTable.status == ActiveStatus.ACTIVE.value,
        )
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    account, last_seen_at = row
    if now - last_seen_at > TOUCH_INTERVAL:
        await session.execute(
            update(StoreSessionTable)
            .where(StoreSessionTable.id_hash == digest)
            .values(last_seen_at=now)
        )
    return account


async def delete_session(session: AsyncSession, token: str) -> None:
    await session.execute(
        delete(StoreSessionTable).where(StoreSessionTable.id_hash == token_hash(token))
    )


async def delete_account_sessions(session: AsyncSession, account_id: str) -> None:
    await session.execute(
        delete(StoreSessionTable).where(StoreSessionTable.account_id == account_id)
    )
