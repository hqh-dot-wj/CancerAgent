"""一个请求同一时间最多占一个数据库连接：并发的失败、拒绝不会互相等死，把连接池耗光。

连接池只给一个连接。请求的事务没还掉就另开事务记审计的话，会一直等到超时。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import StoreSettings
from app.enums import MemberRole, StaffRole
from app.main import create_app
from tests.conftest import StoreApi, make_settings
from tests.support.accounts import add_member, add_publisher, add_staff
from tests.support.audits import audit_rows
from tests.support.credentials import WRONG_PASSWORD, give_password
from tests.support.storage import MemoryStorage

pytestmark = pytest.mark.integration
DEADLINE_SECONDS = 10


@pytest.fixture
def settings(pg_url: str) -> StoreSettings:
    return make_settings(database_url=pg_url, db_pool_size=1, db_max_overflow=0)


@pytest.fixture
async def api(
    settings: StoreSettings, db: async_sessionmaker[AsyncSession], storage: MemoryStorage
) -> AsyncIterator[StoreApi]:
    app = create_app(settings=settings, storage=storage)
    async with app.router.lifespan_context(app):
        harness = StoreApi(app=app, settings=settings, db=db)
        yield harness
        for client in harness.clients:
            await client.aclose()


async def _request(client: httpx.AsyncClient, method: str, path: str, body: object) -> str:
    response = await client.request(method, path, json=body)
    return str(response.json()["code"])


async def test_failures_and_refusals_use_one_connection(api: StoreApi) -> None:
    async with api.db() as session, session.begin():
        publisher = await add_publisher(session)
        owner = await add_member(session, publisher)
        await give_password(owner)
        member = await add_member(session, publisher, MemberRole.MEMBER)
        admin = await add_staff(session, StaffRole.ADMIN)
    anonymous = api.anonymous()
    owner_client, member_client, admin_client = [
        await api.sign_in(account) for account in (owner, member, admin)
    ]
    login = {"email": owner.email, "password": WRONG_PASSWORD}
    invite = {"email": member.email, "role": "member"}
    create = {"name": "example", "display_name": "重名", "owner_email": "new@example.test"}
    calls = [
        (anonymous, "POST", "/auth/login", login, "LOGIN_FAILED"),
        (owner_client, "POST", "/auth/totp", {"password": WRONG_PASSWORD}, "PASSWORD_INVALID"),
        (member_client, "GET", "/publishers/example/members", None, "PERMISSION_DENIED"),
        (owner_client, "GET", "/publishers/other/members", None, "PUBLISHER_NOT_FOUND"),
        (owner_client, "POST", "/publishers/example/invitations", invite, "EMAIL_TAKEN"),
        (owner_client, "POST", "/namespaces/com.other/verify", None, "NAMESPACE_NOT_FOUND"),
        (admin_client, "POST", "/publishers", create, "PUBLISHER_EXISTS"),
        (admin_client, "POST", f"/admin/accounts/{admin.id}/disable", None, "CANNOT_DISABLE_SELF"),
    ]
    async with asyncio.timeout(DEADLINE_SECONDS):
        codes = await asyncio.gather(
            *(_request(client, method, path, body) for client, method, path, body, _ in calls)
        )
    assert codes == [expected for *_, expected in calls]
    recorded = {row.error_code for row in await audit_rows(api.db)}
    assert recorded == set(codes)
