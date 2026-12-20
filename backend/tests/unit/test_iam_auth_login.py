"""登录与退出接口（设计 3.1、3.3）：成功流程与 Cookie、各失败分支、失败计数与锁定、退出。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from argon2 import PasswordHasher, Type

from app.core.config import Settings
from app.iam import auth_service
from app.iam.api.auth import router
from app.iam.passwords import (
    MAX_PASSWORD_LENGTH,
    hash_password,
    needs_rehash,
    normalize_password,
    verify_password,
)
from app.iam.permissions import PERMISSION_CODES
from app.iam.ports import LoginLocked, LoginReserved, UserRecord, UserStatus
from tests.helpers.iam_app import CSRF_HEADERS, TEST_CLIENT_IP, IamTestApp, build_iam_app
from tests.helpers.iam_auth_support import (
    LOGIN_URL,
    LOGOUT_URL,
    ME_URL,
    NEW_PASSWORD,
    PASSWORD,
    WRONG_PASSWORD,
    post_login,
    session_cookies,
)

pytestmark = pytest.mark.unit

LOCKOUT_SECONDS = 600
CLOCK_SLACK = timedelta(seconds=30)
MAX_ATTEMPTS = 3


async def stored(h: IamTestApp, user: UserRecord) -> UserRecord:
    current = await h.store.get_user(user.id)
    assert current is not None
    return current


def spy_on_verify(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """记下登录流程真正校验过的每个密码（仍走真实校验）。"""
    checked: list[str] = []

    async def spy(password_hash: str, plain: str) -> bool:
        checked.append(plain)
        return await verify_password(password_hash, plain)

    monkeypatch.setattr(auth_service, "verify_password", spy)
    return checked


# ---------------------------------------------------------------- 成功


async def test_login_returns_me_and_sets_session_cookie(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user(
            "alice",
            password=PASSWORD,
            permissions={"iam.user.read", "audit.log.read"},
            display_name="爱丽丝",
        )
        client = h.client()
        resp = await post_login(client, "alice", PASSWORD)

        assert resp.status_code == HTTPStatus.OK
        expected_me = {
            "user": {"id": user.id, "username": "alice", "display_name": "爱丽丝", "email": None},
            "permissions": ["audit.log.read", "iam.user.read"],
            "is_super_admin": False,
            "must_change_password": False,
            "password_policy": {
                "min_length": test_settings.password_min_length,
                "max_length": MAX_PASSWORD_LENGTH,
            },
        }
        assert resp.json() == expected_me

        [cookie] = session_cookies(resp)
        assert cookie.name == "ap_session"
        assert cookie.has("httponly")
        assert cookie.attrs["samesite"].lower() == "strict"
        assert cookie.attrs["path"] == "/"
        assert cookie.attrs["max-age"] == str(test_settings.session_ttl_seconds)
        assert not cookie.has("domain")
        assert not cookie.has("secure")  # dev 环境走 http

        record = await h.sessions.resolve_session(cookie.value)
        assert record is not None
        assert (record.user_id, record.ip) == (user.id, TEST_CLIENT_IP)
        assert (await client.get(ME_URL)).json() == expected_me

        current = await stored(h, user)
        assert current.last_login_at is not None
        assert abs(datetime.now(UTC) - current.last_login_at) < CLOCK_SLACK
        assert (current.last_login_ip, current.failed_login_count) == (TEST_CLIENT_IP, 0)


async def test_username_is_trimmed_and_case_folded(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        await h.create_user("alice", password=PASSWORD)
        resp = await post_login(h.client(), "  ALICE ", PASSWORD)
        assert resp.status_code == HTTPStatus.OK
        assert resp.json()["user"]["username"] == "alice"


async def test_secure_cookie_uses_host_prefix(test_settings: Settings) -> None:
    settings = test_settings.model_copy(update={"session_cookie_secure": True})
    async with build_iam_app(router, settings=settings) as h:
        await h.create_user("alice", password=PASSWORD)
        transport = httpx.ASGITransport(app=h.app)
        async with httpx.AsyncClient(
            transport=transport, base_url="https://testserver", headers=CSRF_HEADERS
        ) as client:
            resp = await post_login(client, "alice", PASSWORD)
            [cookie] = session_cookies(resp)
            assert cookie.name == "__Host-ap_session"
            assert cookie.has("secure")
            assert cookie.has("httponly")
            assert cookie.attrs["samesite"].lower() == "strict"
            assert cookie.attrs["path"] == "/"
            assert not cookie.has("domain")
            assert (await client.get(ME_URL)).status_code == HTTPStatus.OK


async def test_super_admin_gets_full_permission_catalog(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        await h.create_user("root", password=PASSWORD, super_admin=True)
        body = (await post_login(h.client(), "root", PASSWORD)).json()
        assert body["is_super_admin"] is True
        assert body["permissions"] == sorted(PERMISSION_CODES)


async def test_outdated_hash_is_upgraded_on_login(test_settings: Settings) -> None:
    old_hasher = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1, type=Type.ID)
    old_hash = old_hasher.hash(normalize_password(PASSWORD))
    assert needs_rehash(old_hash)
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        await h.store.update_user(user.id, {"password_hash": old_hash})

        assert (await post_login(h.client(), "alice", PASSWORD)).status_code == HTTPStatus.OK
        current = await stored(h, user)
        assert current.password_hash is not None
        assert current.password_hash != old_hash
        assert not needs_rehash(current.password_hash)
        assert await verify_password(current.password_hash, PASSWORD)
        assert h.audit.rows[-1].summary == {"username": "alice", "rehashed": True}


# ---------------------------------------------------------------- 失败分支


async def test_wrong_password_is_counted_and_success_resets_it(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        client = h.client()
        for expected in (1, 2):
            resp = await post_login(client, "alice", WRONG_PASSWORD)
            assert resp.status_code == HTTPStatus.UNAUTHORIZED
            assert resp.json()["code"] == "INVALID_CREDENTIALS"
            assert session_cookies(resp) == []
            assert (await stored(h, user)).failed_login_count == expected

        assert (await post_login(client, "alice", PASSWORD)).status_code == HTTPStatus.OK
        current = await stored(h, user)
        assert (current.failed_login_count, current.locked_until) == (0, None)


async def test_reaching_max_failures_locks_even_the_correct_password(
    test_settings: Settings,
) -> None:
    settings = test_settings.model_copy(
        update={"login_max_failures": 3, "login_lockout_seconds": LOCKOUT_SECONDS}
    )
    async with build_iam_app(router, settings=settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        client = h.client()
        for _ in range(3):
            resp = await post_login(client, "alice", WRONG_PASSWORD)
            assert resp.status_code == HTTPStatus.UNAUTHORIZED
            assert resp.json()["code"] == "INVALID_CREDENTIALS"

        locked = await stored(h, user)
        assert locked.failed_login_count == 0  # 锁定时计数清零
        assert locked.locked_until is not None
        expected_until = datetime.now(UTC) + timedelta(seconds=LOCKOUT_SECONDS)
        assert abs(locked.locked_until - expected_until) < CLOCK_SLACK

        resp = await post_login(client, "alice", PASSWORD)
        assert resp.status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert resp.json()["code"] == "ACCOUNT_LOCKED"
        assert resp.json()["title"] == "账号已锁定，请稍后再试或联系管理员"
        assert session_cookies(resp) == []
        # 锁定期间不校验密码，也不再计数
        again = await stored(h, user)
        assert (again.failed_login_count, again.locked_until) == (0, locked.locked_until)
        assert await h.sessions.list_user_sessions(user.id) == []


async def test_expired_lock_no_longer_blocks_login(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        await h.store.update_user(
            user.id,
            {"failed_login_count": 2, "locked_until": datetime.now(UTC) - timedelta(seconds=1)},
        )
        assert (await post_login(h.client(), "alice", PASSWORD)).status_code == HTTPStatus.OK
        current = await stored(h, user)
        assert (current.failed_login_count, current.locked_until) == (0, None)


async def test_disabled_account_is_revealed_only_with_correct_password(
    test_settings: Settings,
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        await h.store.update_user(user.id, {"status": UserStatus.DISABLED})
        client = h.client()

        wrong = await post_login(client, "alice", WRONG_PASSWORD)
        assert wrong.status_code == HTTPStatus.UNAUTHORIZED
        assert wrong.json()["code"] == "INVALID_CREDENTIALS"
        assert (await stored(h, user)).failed_login_count == 1

        right = await post_login(client, "alice", PASSWORD)
        assert right.status_code == HTTPStatus.FORBIDDEN
        assert right.json()["code"] == "ACCOUNT_DISABLED"
        assert right.json()["title"] == "账号已停用，请联系管理员"
        assert session_cookies(right) == []
        assert await h.sessions.list_user_sessions(user.id) == []


async def test_user_deleted_after_lookup_is_treated_as_unknown(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """查到之后、占名额之前账号被删：和用户不存在一样回应、做假校验、不校验密码、匿名审计。"""
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        client = h.client()
        unknown = await post_login(client, "nobody", WRONG_PASSWORD)
        lookup = h.store.get_user_by_username

        async def deleted_after_lookup(username: str) -> UserRecord | None:
            found = await lookup(username)
            await h.store.soft_delete_user(user.id, datetime.now(UTC))
            return found

        dummies: list[str] = []

        async def dummy_spy(plain: str) -> None:
            dummies.append(plain)

        monkeypatch.setattr(h.store, "get_user_by_username", deleted_after_lookup)
        monkeypatch.setattr(auth_service, "dummy_verify", dummy_spy)
        checked = spy_on_verify(monkeypatch)
        resp = await post_login(client, "alice", WRONG_PASSWORD)
        assert (resp.status_code, resp.json()) == (unknown.status_code, unknown.json())
        assert (checked, dummies) == ([], [WRONG_PASSWORD])
        row = h.audit.rows[-1]
        assert (row.actor_type, row.actor_id) == ("anonymous", None)
        assert row.summary == {"username": "alice"}


# ---------------------------------------------------------------- 先占名额再校验


@pytest.mark.parametrize("password", [PASSWORD, WRONG_PASSWORD], ids=["correct", "wrong"])
async def test_locked_account_is_refused_without_verifying_password(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch, password: str
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        until = datetime.now(UTC) + timedelta(minutes=5)
        locked = await h.store.update_user(user.id, {"locked_until": until})
        checked = spy_on_verify(monkeypatch)
        resp = await post_login(h.client(), "alice", password)
        assert resp.status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert resp.json()["code"] == "ACCOUNT_LOCKED"
        assert checked == []
        assert await stored(h, user) == locked


async def test_lock_set_after_lookup_is_enforced_by_the_reservation(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """查到用户时还没锁、占名额前被并发请求锁上：以原子占名额为准，正确密码也不校验、不放行。"""
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        lookup = h.store.get_user_by_username

        async def locked_after_lookup(username: str) -> UserRecord | None:
            found = await lookup(username)
            until = datetime.now(UTC) + timedelta(minutes=5)
            await h.store.update_user(user.id, {"locked_until": until})
            return found

        monkeypatch.setattr(h.store, "get_user_by_username", locked_after_lookup)
        checked = spy_on_verify(monkeypatch)
        resp = await post_login(h.client(), "alice", PASSWORD)
        assert resp.status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert resp.json()["code"] == "ACCOUNT_LOCKED"
        assert checked == []
        assert (await stored(h, user)).failed_login_count == 0
        assert await h.sessions.list_user_sessions(user.id) == []
        # 锁定期内的审计按账号节流，走独立事务
        assert h.audit.detached_rows[-1].summary == {"username": "alice"}


async def test_correct_password_on_the_last_allowed_attempt_logs_in(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """第 max 次占名额时就触发了锁定，但这次在名额内：密码正确照样登录成功，并清掉这把锁。"""
    settings = test_settings.model_copy(update={"login_max_failures": MAX_ATTEMPTS})
    async with build_iam_app(router, settings=settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        reservations: list[LoginReserved | LoginLocked | None] = []
        reserve = h.store.reserve_login_attempt

        async def recorded(user_id: str, **kwargs: Any) -> LoginReserved | LoginLocked | None:
            result = await reserve(user_id, **kwargs)
            reservations.append(result)
            return result

        monkeypatch.setattr(h.store, "reserve_login_attempt", recorded)
        client = h.client()
        for _ in range(MAX_ATTEMPTS - 1):
            wrong = await post_login(client, "alice", WRONG_PASSWORD)
            assert wrong.status_code == HTTPStatus.UNAUTHORIZED
        assert (await post_login(client, "alice", PASSWORD)).status_code == HTTPStatus.OK
        assert reservations[-1] == LoginReserved(
            MAX_ATTEMPTS, locks=True, password_hash=user.password_hash, status=UserStatus.ACTIVE
        )
        current = await stored(h, user)
        assert (current.failed_login_count, current.locked_until) == (0, None)


async def test_password_changed_after_lookup_is_checked_against_the_new_hash(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """查到用户之后、占名额之前改密已提交：以占名额时锁住那一行的新哈希为准，旧密码登录不了。"""
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        new_hash = await hash_password(NEW_PASSWORD)
        lookup = h.store.get_user_by_username

        async def changed_after_lookup(username: str) -> UserRecord | None:
            found = await lookup(username)
            await h.store.update_user(user.id, {"password_hash": new_hash})
            return found

        monkeypatch.setattr(h.store, "get_user_by_username", changed_after_lookup)
        client = h.client()
        old = await post_login(client, "alice", PASSWORD)
        assert old.status_code == HTTPStatus.UNAUTHORIZED
        assert old.json()["code"] == "INVALID_CREDENTIALS"
        assert session_cookies(old) == []
        assert await h.sessions.list_user_sessions(user.id) == []
        assert (await stored(h, user)).failed_login_count == 1

        # 新密码对得上新哈希：请求开头读到的旧记录不影响结果，也不会把旧哈希写回去
        assert (await post_login(client, "alice", NEW_PASSWORD)).status_code == HTTPStatus.OK
        assert (await stored(h, user)).password_hash == new_hash


async def test_account_disabled_after_lookup_is_refused(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """查到用户之后、占名额之前被停用：以占名额时锁住那一行的状态为准，正确密码也不发会话。"""
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        lookup = h.store.get_user_by_username

        async def disabled_after_lookup(username: str) -> UserRecord | None:
            found = await lookup(username)
            await h.store.update_user(user.id, {"status": UserStatus.DISABLED})
            return found

        monkeypatch.setattr(h.store, "get_user_by_username", disabled_after_lookup)
        resp = await post_login(h.client(), "alice", PASSWORD)
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == "ACCOUNT_DISABLED"
        assert session_cookies(resp) == []
        assert await h.sessions.list_user_sessions(user.id) == []
        current = await stored(h, user)
        assert (current.failed_login_count, current.last_login_at) == (0, None)


async def test_correct_password_on_disabled_account_never_locks_it(
    test_settings: Settings,
) -> None:
    """停用账号用正确密码反复登录：每次都回「已停用」，预占的次数随即清掉，不会被锁成「已锁定」。"""
    settings = test_settings.model_copy(update={"login_max_failures": MAX_ATTEMPTS})
    async with build_iam_app(router, settings=settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        await h.store.update_user(user.id, {"status": UserStatus.DISABLED})
        client = h.client()
        for _ in range(MAX_ATTEMPTS + 1):
            resp = await post_login(client, "alice", PASSWORD)
            assert resp.json()["code"] == "ACCOUNT_DISABLED"
        current = await stored(h, user)
        assert (current.failed_login_count, current.locked_until) == (0, None)


async def test_unknown_and_deleted_users_get_invalid_credentials(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        gone = await h.create_user("gone", password=PASSWORD)
        await h.store.soft_delete_user(gone.id, datetime.now(UTC))
        client = h.client()
        for username in ("nobody", "gone"):
            resp = await post_login(client, username, PASSWORD)
            assert resp.status_code == HTTPStatus.UNAUTHORIZED
            assert resp.json()["code"] == "INVALID_CREDENTIALS"
            assert session_cookies(resp) == []


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"username": "", "password": PASSWORD}, id="empty-username"),
        pytest.param({"username": "alice", "password": ""}, id="empty-password"),
        pytest.param(
            {"username": "alice", "password": "x" * (MAX_PASSWORD_LENGTH + 1)}, id="too-long"
        ),
        pytest.param({"username": "alice"}, id="missing-password"),
    ],
)
async def test_malformed_login_body_is_rejected_without_echo(
    test_settings: Settings, payload: dict[str, str]
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        resp = await h.client().post(LOGIN_URL, json=payload)
        assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        assert resp.json()["code"] == "VALIDATION_ERROR"
        assert PASSWORD not in resp.text
        assert h.audit.all_rows() == []


# ---------------------------------------------------------------- 退出


async def test_logout_revokes_session_and_clears_cookie(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD, display_name="爱丽丝")
        client = h.client()
        [issued] = session_cookies(await post_login(client, "alice", PASSWORD))

        resp = await client.post(LOGOUT_URL)
        assert resp.status_code == HTTPStatus.NO_CONTENT
        assert resp.content == b""
        [cleared] = session_cookies(resp)
        assert (cleared.name, cleared.value) == (issued.name, "")
        assert cleared.attrs["max-age"] == "0"
        assert cleared.has("httponly")
        assert cleared.attrs["samesite"].lower() == "strict"
        assert cleared.attrs["path"] == "/"
        assert not cleared.has("domain")

        assert await h.sessions.resolve_session(issued.value) is None
        assert (await h.client(token=issued.value).get(ME_URL)).status_code == (
            HTTPStatus.UNAUTHORIZED
        )
        [row] = [r for r in h.audit.rows if r.action == "auth.logout"]
        assert (row.outcome, row.category, row.actor_type) == ("success", "auth", "user")
        assert (row.actor_id, row.actor_name, row.resource_id) == (user.id, "爱丽丝", user.id)


async def test_logout_without_valid_session_still_clears_cookie(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        for client in (h.client(), h.client(token="not-a-real-session-token")):
            resp = await client.post(LOGOUT_URL)
            assert resp.status_code == HTTPStatus.NO_CONTENT
            [cleared] = session_cookies(resp)
            assert (cleared.name, cleared.attrs["max-age"]) == (h.cookie_name, "0")
        assert h.audit.all_rows() == []


# ---------------------------------------------------------------- 审计里的用户名


@pytest.mark.parametrize(
    ("name", "summary"),
    [
        ("abc", {"username": "abc"}),
        ("zhang.san-2_x", {"username": "zhang.san-2_x"}),
        ("a" * 64, {"username": "a" * 64}),
        ("ab", {"username_valid": False, "length": 2}),
        ("a" * 65, {"username_valid": False, "length": 65}),
        ("-abc", {"username_valid": False, "length": 4}),
        ("zhang san", {"username_valid": False, "length": 9}),
        ("tr0ub4dor&3", {"username_valid": False, "length": 11}),
        ("", {"username_valid": False, "length": 0}),
    ],
)
def test_attempted_username_keeps_only_well_formed_names(
    name: str, summary: dict[str, object]
) -> None:
    assert auth_service.attempted_username(name) == summary
