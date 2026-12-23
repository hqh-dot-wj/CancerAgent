"""会话的有效期、空闲过期和注销（docs/design/store-v1.md 4.2）。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.sessions import (
    create_session,
    delete_account_sessions,
    delete_session,
    resolve_session,
)
from app.accounts.tables import StoreAccountTable, StoreSessionTable
from app.config import StoreSettings
from app.enums import ActiveStatus
from app.ids import utcnow
from tests.support.accounts import add_staff

pytestmark = pytest.mark.integration
type Factory = async_sessionmaker[AsyncSession]


async def _signed_in(db: Factory, settings: StoreSettings) -> tuple[StoreAccountTable, str]:
    async with db() as session, session.begin():
        account = await add_staff(session)
        return account, await create_session(session, account.id, settings, now=utcnow())


async def test_token_is_stored_hashed(db: Factory, settings: StoreSettings) -> None:
    _, token = await _signed_in(db, settings)
    async with db() as session:
        row = (await session.scalars(select(StoreSessionTable))).one()
    assert row.id_hash != token
    assert token not in row.id_hash


async def test_idle_and_absolute_expiry(db: Factory, settings: StoreSettings) -> None:
    account, token = await _signed_in(db, settings)
    start = utcnow()
    idle = timedelta(seconds=settings.session_idle_seconds)
    step = idle - timedelta(minutes=1)
    async with db() as session, session.begin():
        # 一直在用：每次都没到空闲期限，直到撞上绝对期限
        for count in range(1, 6):
            found = await resolve_session(session, token, settings, now=start + step * count)
            assert found is not None and found.id == account.id
        late = start + timedelta(seconds=settings.session_ttl_seconds + 1)
        assert await resolve_session(session, token, settings, now=late) is None

    account, token = await _signed_in(db, settings)
    async with db() as session, session.begin():
        after_idle = utcnow() + idle + timedelta(seconds=1)
        assert await resolve_session(session, token, settings, now=after_idle) is None


async def test_disabled_account_loses_access(db: Factory, settings: StoreSettings) -> None:
    account, token = await _signed_in(db, settings)
    async with db() as session, session.begin():
        row = await session.get_one(StoreAccountTable, account.id)
        row.status = ActiveStatus.DISABLED.value
        await session.flush()
        assert await resolve_session(session, token, settings, now=utcnow()) is None


async def test_sign_out_one_and_all(db: Factory, settings: StoreSettings) -> None:
    account, first = await _signed_in(db, settings)
    async with db() as session, session.begin():
        now = utcnow()
        second = await create_session(session, account.id, settings, now=now)
        await delete_session(session, first)
        assert await resolve_session(session, first, settings, now=now) is None
        assert await resolve_session(session, second, settings, now=now) is not None
        await delete_account_sessions(session, account.id)
        assert await resolve_session(session, second, settings, now=now) is None
