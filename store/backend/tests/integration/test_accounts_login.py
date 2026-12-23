"""登录和退出（docs/design/store-v1.md 4.2）：从错误看不出账号存在与否，并发下计数和锁定也准。"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import timedelta

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import Response
from sqlalchemy import func, select

from app.accounts import passwords
from app.accounts.cookies import set_session_cookie
from app.accounts.tables import StoreAccountTable, StoreSessionTable
from app.enums import ActiveStatus, StaffRole
from app.ids import utcnow
from tests.conftest import StoreApi, make_settings
from tests.support.accounts import add_member, add_publisher, add_staff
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
    """有密码、没绑两步验证的发布者负责人。"""
    async with api.db() as session, session.begin():
        account = await add_member(session, await add_publisher(session))
        await give_password(account)
    return account


@pytest.fixture
async def staff(api: StoreApi) -> tuple[StoreAccountTable, str]:
    """有密码、绑了两步验证的审核员，和他的密钥。"""
    async with api.db() as session, session.begin():
        account = await add_staff(session)
        await give_password(account)
        secret = bind_totp(account, api.settings)
    return account, secret


async def _login(
    client: httpx.AsyncClient, email: str, password: str = PASSWORD, code: str | None = None
) -> httpx.Response:
    body = {"email": email, "password": password, "totp_code": code}
    return await client.post("/auth/login", json=body)


async def _codes(responses: list[httpx.Response]) -> Counter[str]:
    return Counter(
        "ok" if response.is_success else str(response.json()["code"]) for response in responses
    )


async def test_login_returns_me_and_a_working_cookie(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    client = api.anonymous()
    response = await _login(client, f"  {owner.email.upper()} ")
    assert response.status_code == 200
    assert response.json() == {
        "id": owner.id,
        "email": owner.email,
        "display_name": owner.display_name,
        "kind": "publisher",
        "staff_role": None,
        "totp_enabled": False,
        "publisher": {
            "name": "example",
            "display_name": "example 科技",
            "status": "active",
            "role": "owner",
        },
    }
    assert (await client.get("/me")).json() == response.json()

    (event,) = await audit_rows(api.db, "auth.login")
    assert (event.outcome, event.error_code) == ("success", None)
    assert (event.actor_id, event.actor_email, event.ip) == (owner.id, owner.email, "203.0.113.10")
    assert (event.target_type, event.target_id) == ("account", owner.id)


@pytest.mark.parametrize(("app_env", "secure"), [("dev", False), ("staging", True)])
def test_cookie_attributes(app_env: str, secure: bool) -> None:
    response = Response()
    set_session_cookie(response, make_settings(app_env=app_env), "test-token")
    name, *attributes = response.headers["set-cookie"].split("; ")
    expected = {"HttpOnly", "Max-Age=43200", "Path=/", "SameSite=strict"}
    assert name == "store_session=test-token"
    assert set(attributes) == expected | ({"Secure"} if secure else set())


async def test_every_refusal_looks_the_same_but_is_audited(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    async with api.db() as session, session.begin():
        publisher = await add_publisher(session, "beta", namespaces=())
        locked, disabled, no_password = [await add_member(session, publisher) for _ in range(3)]
        for account in (locked, disabled):
            await give_password(account)
        locked.locked_until = utcnow() + timedelta(minutes=5)
        disabled.status = ActiveStatus.DISABLED.value

    client = api.anonymous()
    attempts = [
        ("nobody@store.test", PASSWORD, None, "LOGIN_FAILED"),
        (owner.email, WRONG_PASSWORD, owner.id, "LOGIN_FAILED"),
        (no_password.email, PASSWORD, no_password.id, "LOGIN_FAILED"),
        (locked.email, PASSWORD, locked.id, "LOGIN_LOCKED"),
        (disabled.email, PASSWORD, disabled.id, "ACCOUNT_DISABLED"),
    ]
    shown = set()
    for email, password, _, _ in attempts:
        response = await _login(client, email, password)
        body = response.json()
        shown.add((response.status_code, body["code"], body["title"], body.get("detail")))
        assert "set-cookie" not in response.headers
    assert shown == {(401, "LOGIN_FAILED", "邮箱或密码不正确", None)}

    rows = await audit_rows(api.db, "auth.login")
    assert [(row.actor_email, row.target_id, row.error_code) for row in rows] == [
        (email, account_id, reason) for email, _, account_id, reason in attempts
    ]
    assert {(row.outcome, row.actor_id) for row in rows} == {("failed", None)}
    assert PASSWORD not in repr([row.summary for row in rows])


async def test_unknown_email_costs_the_same_password_check(
    api: StoreApi, owner: StoreAccountTable, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[str] = []
    verify = passwords._HASHER.verify

    class Spy:
        """记下每次拿来校验的哈希。"""

        def verify(self, password_hash: str, encoded: bytes) -> bool:
            checked.append(password_hash)
            return verify(password_hash, encoded)

        def __getattr__(self, name: str) -> object:
            return getattr(PasswordHasher(), name)

    dummy = passwords._dummy_hash()
    monkeypatch.setattr(passwords, "_HASHER", Spy())
    client = api.anonymous()
    for email in ("nobody@store.test", owner.email):
        await _login(client, email, WRONG_PASSWORD)
    assert owner.password_hash is not None
    assert checked == [dummy, owner.password_hash]
    # 开头到最后一个 $ 之前的盐以前是算法和参数：一样就花一样的时间
    assert dummy.split("$")[:4] == owner.password_hash.split("$")[:4]


async def test_concurrent_failures_are_all_counted_and_lock_once(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    client = api.anonymous()
    total = 12
    responses = await asyncio.gather(
        *(_login(client, owner.email, WRONG_PASSWORD) for _ in range(total))
    )
    assert await _codes(list(responses)) == {"LOGIN_FAILED": total}
    limit = api.settings.login_max_failures
    reasons = Counter(code for _, code in await audit_brief(api.db, "auth.login"))
    assert reasons == {"LOGIN_FAILED": limit, "LOGIN_LOCKED": total - limit}

    row = await reload_account(api.db, owner.id)
    assert row.locked_until is not None
    assert row.failed_logins == 0
    # 锁定以后密码对了也不行，对外看不出来
    response = await _login(client, owner.email)
    assert (response.status_code, response.json()["code"]) == (401, "LOGIN_FAILED")


async def test_failure_count_survives_the_401_and_resets_on_success(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    client = api.anonymous()
    for expected in (1, 2):
        await _login(client, owner.email, WRONG_PASSWORD)
        assert (await reload_account(api.db, owner.id)).failed_logins == expected
    assert (await _login(client, owner.email)).status_code == 200
    assert (await reload_account(api.db, owner.id)).failed_logins == 0


async def test_lock_ends_after_the_lockout(api: StoreApi, owner: StoreAccountTable) -> None:
    async with api.db() as session, session.begin():
        row = await session.get(StoreAccountTable, owner.id)
        assert row is not None
        row.locked_until = utcnow() - timedelta(seconds=1)
    assert (await _login(api.anonymous(), owner.email)).status_code == 200
    assert (await reload_account(api.db, owner.id)).locked_until is None


async def test_totp_is_asked_for_then_checked(
    api: StoreApi, staff: tuple[StoreAccountTable, str]
) -> None:
    account, secret = staff
    client = api.anonymous()
    missing = await _login(client, account.email)
    assert (missing.status_code, missing.json()["code"]) == (401, "TOTP_REQUIRED")
    assert await audit_rows(api.db, "auth.login") == []

    wrong = await _login(client, account.email, code=wrong_code(secret))
    assert (wrong.status_code, wrong.json()["code"]) == (401, "TOTP_INVALID")
    assert (await reload_account(api.db, account.id)).failed_logins == 1

    right = await _login(client, account.email, code=code_for(secret))
    assert right.status_code == 200
    assert (right.json()["staff_role"], right.json()["totp_enabled"]) == ("reviewer", True)
    assert await audit_brief(api.db, "auth.login") == [
        ("failed", "TOTP_INVALID"),
        ("success", None),
    ]


async def test_wrong_password_never_reveals_that_totp_is_bound(
    api: StoreApi, staff: tuple[StoreAccountTable, str]
) -> None:
    account, secret = staff
    response = await _login(api.anonymous(), account.email, WRONG_PASSWORD, code_for(secret))
    assert response.json()["code"] == "LOGIN_FAILED"
    # 密码不对时不动验证码：本人还能用它登录
    assert (await reload_account(api.db, account.id)).totp_last_step is None


async def test_known_password_does_not_give_unlimited_code_guesses(
    api: StoreApi, staff: tuple[StoreAccountTable, str]
) -> None:
    """只带密码的请求（TOTP_REQUIRED）不清零计数，穿插着猜验证码照样会锁定。"""
    account, secret = staff
    client = api.anonymous()
    for _ in range(api.settings.login_max_failures):
        assert (await _login(client, account.email)).json()["code"] == "TOTP_REQUIRED"
        await _login(client, account.email, code=wrong_code(secret))
    response = await _login(client, account.email, code=code_for(secret))
    assert response.json()["code"] == "LOGIN_FAILED"
    assert (await audit_brief(api.db, "auth.login"))[-1] == ("failed", "LOGIN_LOCKED")


async def test_one_totp_code_opens_only_one_session(
    api: StoreApi, staff: tuple[StoreAccountTable, str]
) -> None:
    account, secret = staff
    client = api.anonymous()
    code = code_for(secret)
    responses = await asyncio.gather(*(_login(client, account.email, code=code) for _ in range(4)))
    assert await _codes(list(responses)) == {"ok": 1, "TOTP_INVALID": 3}
    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(StoreSessionTable)) == 1


@pytest.mark.parametrize("role", list(StaffRole))
async def test_staff_without_totp_cannot_log_in(api: StoreApi, role: StaffRole) -> None:
    async with api.db() as session, session.begin():
        account = await add_staff(session, role, totp=False)
        await give_password(account)
    client = api.anonymous()
    response = await _login(client, account.email)
    assert (response.status_code, response.json()["code"]) == (403, "TOTP_SETUP_REQUIRED")
    assert (await client.get("/me")).status_code == 401
    assert await audit_brief(api.db, "auth.login") == [("failed", "TOTP_SETUP_REQUIRED")]


async def test_ip_limit_counts_failures_of_every_account(
    api: StoreApi, owner: StoreAccountTable, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api.settings, "login_ip_per_minute", 3)
    client = api.anonymous()
    for index in range(3):
        response = await _login(client, f"nobody-{index}@store.test")
        assert response.status_code == 401
    limited = await _login(client, owner.email)
    assert (limited.status_code, limited.json()["code"]) == (429, "LOGIN_RATE_LIMITED")
    # 被限流的不再记审计，免得刷满它
    rows = await audit_rows(api.db, "auth.login")
    assert len(rows) == 3

    async with api.db() as session, session.begin():
        for row in rows:
            row.at = utcnow() - timedelta(seconds=61)
            await session.merge(row)
    assert (await _login(client, owner.email)).status_code == 200


async def test_old_hash_parameters_are_upgraded_on_login(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    weaker = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(PASSWORD)
    async with api.db() as session, session.begin():
        row = await session.get(StoreAccountTable, owner.id)
        assert row is not None
        row.password_hash = weaker
    client = api.anonymous()
    assert (await _login(client, owner.email)).status_code == 200
    upgraded = (await reload_account(api.db, owner.id)).password_hash
    assert upgraded is not None
    assert upgraded != weaker
    assert not passwords.needs_rehash(upgraded)

    assert (await _login(client, owner.email)).status_code == 200
    assert (await reload_account(api.db, owner.id)).password_hash == upgraded


async def test_full_width_password_is_the_same_password(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    full_width = PASSWORD.translate({ord(char): ord(char) + 0xFEE0 for char in PASSWORD})
    assert full_width != PASSWORD
    assert (await _login(api.anonymous(), owner.email, full_width)).status_code == 200


async def test_password_that_is_not_valid_text_is_just_wrong(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    """JSON 里能写出孤立的代理字符，编不成 UTF-8：是 401，不是 500。"""
    body = f'{{"email": "{owner.email}", "password": "\\ud800"}}'
    headers = {"content-type": "application/json"}
    response = await api.anonymous().post("/auth/login", content=body, headers=headers)
    assert (response.status_code, response.json()["code"]) == (401, "LOGIN_FAILED")


async def test_logging_in_again_ends_the_old_session(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    client = api.anonymous()
    await _login(client, owner.email)
    old_token = client.cookies["store_session"]
    await _login(client, owner.email)
    assert client.cookies["store_session"] != old_token
    assert (await client.get("/me")).status_code == 200
    assert (await api.anonymous(store_session=old_token).get("/me")).status_code == 401


async def test_logout_ends_the_session_and_clears_the_cookie(
    api: StoreApi, owner: StoreAccountTable
) -> None:
    client = api.anonymous()
    await _login(client, owner.email)
    token = client.cookies["store_session"]
    response = await client.post("/auth/logout")
    assert response.status_code == 204
    assert "Max-Age=0" in response.headers["set-cookie"]
    assert "store_session" not in client.cookies
    assert (await api.anonymous(store_session=token).get("/me")).status_code == 401
    assert (await api.anonymous().post("/auth/logout")).status_code == 204


@pytest.mark.parametrize("email", ["a\x00b@store.test", "a\u200bb@store.test", "nobody"])
async def test_malformed_email_is_a_validation_error(api: StoreApi, email: str) -> None:
    response = await _login(api.anonymous(), email)
    assert (response.status_code, response.json()["code"]) == (422, "VALIDATION_ERROR")
