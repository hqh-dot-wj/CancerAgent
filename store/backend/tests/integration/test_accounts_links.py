"""设置密码、重置密码的一次性链接（docs/design/store-v1.md 4.2）。"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from app.accounts.management import create_staff, reset_link
from app.accounts.tables import AccountLinkTable, StoreAccountTable
from app.crypto import token_hash
from app.enums import ActiveStatus, StaffRole
from app.ids import utcnow
from tests.conftest import StoreApi
from tests.support.accounts import add_member, add_publisher, add_staff
from tests.support.audits import audit_brief, audit_rows
from tests.support.credentials import (
    NEW_PASSWORD,
    PASSWORD,
    bind_totp,
    code_for,
    give_password,
    reload_account,
    wrong_code,
)

pytestmark = [pytest.mark.integration, pytest.mark.security]
STAFF_EMAIL = "reviewer@store.test"


def _token(url: str) -> str:
    prefix, _, token = url.rpartition("/")
    assert prefix == "http://localhost:5175/links"
    return token


async def _new_staff(api: StoreApi) -> str:
    async with api.db() as session, session.begin():
        link = await create_staff(
            session,
            api.settings,
            email=STAFF_EMAIL,
            display_name="审核员",
            role=StaffRole.REVIEWER,
        )
    return _token(link.url)


async def _reset(api: StoreApi, email: str, *, resets_totp: bool = False) -> str:
    async with api.db() as session, session.begin():
        link = await reset_link(session, api.settings, email=email, resets_totp=resets_totp)
    return _token(link.url)


async def _accept(
    api: StoreApi, token: str, password: str = NEW_PASSWORD, code: str | None = None
) -> httpx.Response:
    body = {"password": password, "totp_code": code}
    return await api.anonymous().post(f"/account-links/{token}/accept", json=body)


async def _login(
    api: StoreApi, email: str, password: str, code: str | None = None
) -> httpx.Response:
    body = {"email": email, "password": password, "totp_code": code}
    return await api.anonymous().post("/auth/login", json=body)


async def _assert_invalid(api: StoreApi, token: str) -> None:
    client = api.anonymous()
    responses = [
        await client.get(f"/account-links/{token}"),
        await client.post(f"/account-links/{token}/totp"),
        await _accept(api, token),
    ]
    assert {(r.status_code, r.json()["code"]) for r in responses} == {(404, "LINK_INVALID")}


async def test_new_staff_sets_password_and_totp_then_logs_in(api: StoreApi) -> None:
    token = await _new_staff(api)
    client = api.anonymous()
    info = (await client.get(f"/account-links/{token}")).json()
    assert (info["email"], info["purpose"], info["totp"]) == (STAFF_EMAIL, "setup", "setup")
    # 没绑两步验证就设不了密码
    skipped = await _accept(api, token, code="123456")
    assert (skipped.status_code, skipped.json()["code"]) == (409, "TOTP_SETUP_NOT_STARTED")

    secret = (await client.post(f"/account-links/{token}/totp")).json()["secret"]
    missing = await _accept(api, token)
    assert (missing.status_code, missing.json()["code"]) == (401, "TOTP_REQUIRED")
    wrong = await _accept(api, token, code=wrong_code(secret))
    assert (wrong.status_code, wrong.json()["code"]) == (401, "TOTP_INVALID")
    assert (await _accept(api, token, code=code_for(secret))).status_code == 204

    # 设置时用掉的验证码不能再用，等下一个
    assert (await _login(api, STAFF_EMAIL, NEW_PASSWORD, code_for(secret))).status_code == 401
    assert (await _login(api, STAFF_EMAIL, NEW_PASSWORD, code_for(secret, 1))).status_code == 200
    await _assert_invalid(api, token)

    rows = await audit_rows(api.db)
    done = [(row.action, row.outcome) for row in rows if row.action != "auth.login"]
    assert done == [
        ("account.create", "success"),
        ("account.link", "success"),
        ("account.password", "failed"),
        ("account.password", "failed"),
        ("account.password", "success"),
        ("auth.totp", "success"),
    ]
    recorded = repr([(row.summary, row.target_id) for row in rows])
    assert all(value not in recorded for value in (token, token_hash(token), secret, NEW_PASSWORD))


async def test_link_token_is_stored_as_a_hash_only(api: StoreApi) -> None:
    token = await _new_staff(api)
    async with api.db() as session:
        row = (await session.scalars(select(AccountLinkTable))).one()
    assert row.token_hash == token_hash(token)
    ttl = row.expires_at - row.created_at
    assert ttl == timedelta(days=api.settings.link_ttl_days)


async def test_reset_for_a_publisher_ends_sessions_and_the_lock(api: StoreApi) -> None:
    async with api.db() as session, session.begin():
        owner = await add_member(session, await add_publisher(session))
        await give_password(owner)
        owner.failed_logins = 3
        owner.locked_until = utcnow() + timedelta(minutes=10)
    signed_in = await api.sign_in(owner)
    token = await _reset(api, owner.email)
    info = (await api.anonymous().get(f"/account-links/{token}")).json()
    assert (info["purpose"], info["totp"]) == ("reset", "none")

    assert (await _accept(api, token)).status_code == 204
    assert (await signed_in.get("/me")).status_code == 401
    assert (await _login(api, owner.email, PASSWORD)).status_code == 401
    assert (await _login(api, owner.email, NEW_PASSWORD)).status_code == 200


async def test_reset_with_totp_bound_needs_the_current_code(api: StoreApi) -> None:
    """只拿到链接的人改不了密码，猜验证码和登录共用一个计数。"""
    async with api.db() as session, session.begin():
        staff = await add_staff(session)
        await give_password(staff)
        secret = bind_totp(staff, api.settings)
    token = await _reset(api, staff.email)
    client = api.anonymous()
    assert (await client.get(f"/account-links/{token}")).json()["totp"] == "verify"
    rebind = await client.post(f"/account-links/{token}/totp")
    assert (rebind.status_code, rebind.json()["code"]) == (409, "TOTP_SETUP_NOT_ALLOWED")
    assert await audit_brief(api.db, "auth.totp") == [("denied", "TOTP_SETUP_NOT_ALLOWED")]

    assert (await _accept(api, token)).json()["code"] == "TOTP_REQUIRED"
    assert (await _accept(api, token, code=code_for(secret))).status_code == 204
    assert (await _login(api, staff.email, NEW_PASSWORD, code_for(secret, 1))).status_code == 200

    token = await _reset(api, staff.email)
    for _ in range(api.settings.login_max_failures):
        assert (await _accept(api, token, code=wrong_code(secret))).status_code == 401
    locked = await _accept(api, token, code=code_for(secret))
    assert (locked.status_code, locked.json()["code"]) == (429, "LOGIN_LOCKED")


async def _staff_with_totp(api: StoreApi) -> tuple[StoreAccountTable, str]:
    async with api.db() as session, session.begin():
        staff = await add_staff(session)
        await give_password(staff)
        secret = bind_totp(staff, api.settings)
    return staff, secret


async def test_totp_reset_changes_nothing_until_the_new_password_is_set(api: StoreApi) -> None:
    """签发了、打开了链接都不算数：登录和换绑照样要旧的验证码。

    已经登录的人也不能拿链接上的新密钥去确认换绑，那样不设新密码就换掉了验证器。
    """
    staff, old = await _staff_with_totp(api)
    signed_in = await api.sign_in(staff)
    token = await _reset(api, staff.email, resets_totp=True)
    client = api.anonymous()
    info = (await client.get(f"/account-links/{token}")).json()
    assert (info["purpose"], info["totp"]) == ("reset", "setup")
    new = (await client.post(f"/account-links/{token}/totp")).json()["secret"]

    assert (await _login(api, staff.email, PASSWORD)).json()["code"] == "TOTP_REQUIRED"
    with_new = await _login(api, staff.email, PASSWORD, code_for(new))
    assert with_new.json()["code"] == "TOTP_INVALID"
    assert (await _login(api, staff.email, PASSWORD, code_for(old))).status_code == 200
    rebind = await signed_in.post("/auth/totp", json={"password": PASSWORD})
    assert rebind.json()["code"] == "TOTP_REQUIRED"
    confirm = await signed_in.post("/auth/totp/confirm", json={"totp_code": code_for(new)})
    assert (confirm.status_code, confirm.json()["code"]) == (409, "TOTP_SETUP_NOT_STARTED")

    # 验证码不对就没兑换成，旧的验证器还在
    assert (await _accept(api, token)).json()["code"] == "TOTP_REQUIRED"
    assert (await _accept(api, token, code=wrong_code(new))).json()["code"] == "TOTP_INVALID"
    row = await reload_account(api.db, staff.id)
    assert (row.password_hash, row.totp_secret_enc) == (staff.password_hash, staff.totp_secret_enc)
    assert (await signed_in.get("/me")).status_code == 200


async def test_totp_reset_swaps_the_authenticator_when_redeemed(api: StoreApi) -> None:
    """兑换以后只认新的验证器，已有的会话全部失效，以前没确认完的换绑也不能接着用。"""
    staff, old = await _staff_with_totp(api)
    signed_in = await api.sign_in(staff)
    body = {"password": PASSWORD, "totp_code": code_for(old)}
    unfinished = (await signed_in.post("/auth/totp", json=body)).json()["secret"]

    token = await _reset(api, staff.email, resets_totp=True)
    new = (await api.anonymous().post(f"/account-links/{token}/totp")).json()["secret"]
    assert (await _accept(api, token, code=code_for(new))).status_code == 204
    await _assert_invalid(api, token)
    assert (await signed_in.get("/me")).status_code == 401
    with_old = await _login(api, staff.email, NEW_PASSWORD, code_for(old, 1))
    assert with_old.json()["code"] == "TOTP_INVALID"
    assert (await _login(api, staff.email, NEW_PASSWORD, code_for(new, 1))).status_code == 200
    again = await api.sign_in(staff)
    confirm = await again.post("/auth/totp/confirm", json={"totp_code": code_for(unfinished)})
    assert confirm.json()["code"] == "TOTP_SETUP_NOT_STARTED"

    (password,) = await audit_rows(api.db, "account.password")
    assert password.summary == {"purpose": "reset", "resets_totp": True}
    (rebound, _) = await audit_rows(api.db, "auth.totp")
    assert (rebound.outcome, rebound.summary) == ("success", {"rebound": True})
    recorded = repr([row.summary for row in await audit_rows(api.db)])
    assert all(value not in recorded for value in (token, old, new, unfinished))


async def test_totp_reset_for_a_publisher_leaves_none(api: StoreApi) -> None:
    """发布者的两步验证是可选的：兑换以后就没有了，要用再自己绑。"""
    async with api.db() as session, session.begin():
        owner = await add_member(session, await add_publisher(session))
        await give_password(owner)
        bind_totp(owner, api.settings)
    signed_in = await api.sign_in(owner)
    token = await _reset(api, owner.email, resets_totp=True)
    client = api.anonymous()
    assert (await client.get(f"/account-links/{token}")).json()["totp"] == "none"
    started = await client.post(f"/account-links/{token}/totp")
    assert (started.status_code, started.json()["code"]) == (409, "TOTP_SETUP_NOT_ALLOWED")
    assert (await _login(api, owner.email, PASSWORD)).json()["code"] == "TOTP_REQUIRED"

    assert (await _accept(api, token)).status_code == 204
    assert (await signed_in.get("/me")).status_code == 401
    me = await _login(api, owner.email, NEW_PASSWORD)
    assert (me.status_code, me.json()["totp_enabled"]) == (200, False)


async def test_a_plain_link_voids_an_earlier_totp_reset(api: StoreApi) -> None:
    """带重置标记的发错了人：再签发一个不带标记的就作废，新的照样要旧的验证码。"""
    staff, _ = await _staff_with_totp(api)
    flagged = await _reset(api, staff.email, resets_totp=True)
    plain = await _reset(api, staff.email)
    await _assert_invalid(api, flagged)
    assert (await api.anonymous().get(f"/account-links/{plain}")).json()["totp"] == "verify"


async def test_only_the_newest_link_works(api: StoreApi) -> None:
    async with api.db() as session, session.begin():
        owner = await add_member(session, await add_publisher(session))
    old = await _reset(api, owner.email)
    new = await _reset(api, owner.email)
    await _assert_invalid(api, old)
    assert (await api.anonymous().get(f"/account-links/{new}")).status_code == 200


async def test_expired_or_disabled_or_unknown_links_look_the_same(api: StoreApi) -> None:
    async with api.db() as session, session.begin():
        publisher = await add_publisher(session)
        expired, disabled = [await add_member(session, publisher) for _ in range(2)]
    expired_token = await _reset(api, expired.email)
    disabled_token = await _reset(api, disabled.email)
    async with api.db() as session, session.begin():
        past = update(AccountLinkTable).where(AccountLinkTable.account_id == expired.id)
        await session.execute(past.values(expires_at=utcnow()))
        stop = update(StoreAccountTable).where(StoreAccountTable.id == disabled.id)
        await session.execute(stop.values(status=ActiveStatus.DISABLED.value))
    for token in (expired_token, disabled_token, "unknown-token"):
        await _assert_invalid(api, token)


async def test_a_link_submitted_twice_at_once_is_used_once(api: StoreApi) -> None:
    async with api.db() as session, session.begin():
        owner = await add_member(session, await add_publisher(session))
    token = await _reset(api, owner.email)
    choices = [f"test-secret-value-{index}" for index in range(11, 15)]
    responses = await asyncio.gather(*(_accept(api, token, choice) for choice in choices))
    assert sorted(response.status_code for response in responses) == [204, 404, 404, 404]
    winner = choices[[response.status_code for response in responses].index(204)]
    assert (await _login(api, owner.email, winner)).status_code == 200
    assert (await reload_account(api.db, owner.id)).password_hash is not None


@pytest.mark.parametrize("password", ["short", "x" * 129])
async def test_password_length_is_checked(api: StoreApi, password: str) -> None:
    token = await _new_staff(api)
    response = await _accept(api, token, password)
    assert (response.status_code, response.json()["code"]) == (422, "VALIDATION_ERROR")
    assert password not in response.text
