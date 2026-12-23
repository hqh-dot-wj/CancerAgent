"""登录以后绑定、换绑两步验证（docs/design/store-v1.md 4.2）：要再验密码，换绑还要现在的验证码。"""

from __future__ import annotations

import httpx
import pytest

from app.accounts.tables import StoreAccountTable
from tests.conftest import StoreApi
from tests.support.accounts import add_member, add_publisher
from tests.support.audits import audit_brief, audit_rows
from tests.support.credentials import (
    PASSWORD,
    WRONG_PASSWORD,
    bind_totp,
    code_for,
    give_password,
    reload_account,
    wrong_code,
)

pytestmark = [pytest.mark.integration, pytest.mark.security]


@pytest.fixture
async def owner(api: StoreApi) -> StoreAccountTable:
    async with api.db() as session, session.begin():
        account = await add_member(session, await add_publisher(session))
        await give_password(account)
    return account


@pytest.fixture
async def client(api: StoreApi, owner: StoreAccountTable) -> httpx.AsyncClient:
    return await api.sign_in(owner)


async def _start(
    client: httpx.AsyncClient, password: str = PASSWORD, code: str | None = None
) -> httpx.Response:
    return await client.post("/auth/totp", json={"password": password, "totp_code": code})


async def _confirm(client: httpx.AsyncClient, code: str) -> httpx.Response:
    return await client.post("/auth/totp/confirm", json={"totp_code": code})


async def _bind(api: StoreApi, owner: StoreAccountTable) -> str:
    async with api.db() as session, session.begin():
        row = await session.get(StoreAccountTable, owner.id)
        assert row is not None
        return bind_totp(row, api.settings)


async def test_binding_takes_effect_after_the_new_code_is_confirmed(
    api: StoreApi, owner: StoreAccountTable, client: httpx.AsyncClient
) -> None:
    started = await _start(client)
    assert started.status_code == 200
    secret = started.json()["secret"]
    assert f"secret={secret}" in started.json()["otpauth_uri"]
    assert (await client.get("/me")).json()["totp_enabled"] is False

    wrong = await _confirm(client, wrong_code(secret))
    assert (wrong.status_code, wrong.json()["code"]) == (401, "TOTP_INVALID")
    assert (await _confirm(client, code_for(secret))).status_code == 204
    assert (await client.get("/me")).json()["totp_enabled"] is True

    # 库里没有明文；确认用掉的验证码不能马上拿去登录
    row = await reload_account(api.db, owner.id)
    assert row.totp_secret_enc is not None
    assert secret not in row.totp_secret_enc
    assert row.totp_pending_enc is None
    login = {"email": owner.email, "password": PASSWORD, "totp_code": code_for(secret)}
    assert (await client.post("/auth/login", json=login)).json()["code"] == "TOTP_INVALID"

    events = await audit_rows(api.db, "auth.totp")
    assert [(row.outcome, row.error_code) for row in events] == [
        ("failed", "TOTP_INVALID"),
        ("success", None),
    ]
    assert events[-1].summary == {"rebound": False}
    assert secret not in repr([row.summary for row in events])


async def test_rebinding_needs_the_current_code_and_keeps_the_old_until_confirmed(
    api: StoreApi, owner: StoreAccountTable, client: httpx.AsyncClient
) -> None:
    old = await _bind(api, owner)
    missing = await _start(client)
    assert (missing.status_code, missing.json()["code"]) == (401, "TOTP_REQUIRED")
    wrong = await _start(client, code=wrong_code(old))
    assert (wrong.status_code, wrong.json()["code"]) == (401, "TOTP_INVALID")

    before = (await reload_account(api.db, owner.id)).totp_secret_enc
    new = (await _start(client, code=code_for(old))).json()["secret"]
    # 换绑中途放弃的话，旧的继续有效
    assert (await reload_account(api.db, owner.id)).totp_secret_enc == before
    assert (await _confirm(client, code_for(new))).status_code == 204
    assert (await reload_account(api.db, owner.id)).totp_secret_enc != before
    assert (await audit_rows(api.db, "auth.totp"))[-1].summary == {"rebound": True}


async def test_wrong_passwords_lock_the_account_here_too(
    api: StoreApi, owner: StoreAccountTable, client: httpx.AsyncClient
) -> None:
    """拿到会话的人不能在这里试密码：和登录共用一个计数。"""
    limit = api.settings.login_max_failures
    for _ in range(limit):
        response = await _start(client, WRONG_PASSWORD)
        assert (response.status_code, response.json()["code"]) == (401, "PASSWORD_INVALID")
    locked = await _start(client)
    assert (locked.status_code, locked.json()["code"]) == (429, "LOGIN_LOCKED")
    assert (await reload_account(api.db, owner.id)).totp_pending_enc is None
    login = {"email": owner.email, "password": PASSWORD}
    assert (await client.post("/auth/login", json=login)).json()["code"] == "LOGIN_FAILED"
    assert await audit_brief(api.db, "auth.totp") == [
        *[("failed", "PASSWORD_INVALID")] * limit,
        ("failed", "LOGIN_LOCKED"),
    ]


async def test_confirm_needs_a_started_binding(api: StoreApi, client: httpx.AsyncClient) -> None:
    response = await _confirm(client, "123456")
    assert (response.status_code, response.json()["code"]) == (409, "TOTP_SETUP_NOT_STARTED")
    assert (await _start(api.anonymous())).status_code == 401
    assert (await _confirm(api.anonymous(), "123456")).status_code == 401
