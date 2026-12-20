"""当前用户与改密接口（设计 3.6）：MeOut 契约、待改密状态、改密后的会话处理、失败分支与限流。"""

from __future__ import annotations

from http import HTTPStatus

import pytest

from app.core.config import Settings
from app.iam.api.auth import router
from app.iam.auth_limits import CHANGE_BUCKET_CAPACITY
from app.iam.passwords import MAX_PASSWORD_LENGTH, verify_password
from app.iam.permissions import PERMISSION_CODES
from app.iam.sessions import session_id_for_token
from tests.helpers.iam_app import build_iam_app
from tests.helpers.iam_auth_support import (
    ME_URL,
    NEW_PASSWORD,
    PASSWORD,
    PASSWORD_URL,
    PROBE_URL,
    WRONG_PASSWORD,
    post_login,
    probe_router,
    session_cookies,
)

pytestmark = pytest.mark.unit

LONG_USERNAME = "alice.wonderland"  # 够长，才能单独触发「不能与用户名相同」


def change(current: str, new: str) -> dict[str, str]:
    return {"current_password": current, "new_password": new}


# ---------------------------------------------------------------- /me


async def test_me_matches_frontend_contract(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        alice = await h.login_as("alice", permissions={"iam.user.read", "audit.log.read"})
        resp = await alice.client.get(ME_URL)
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == {
            "user": {
                "id": alice.user.id,
                "username": "alice",
                "display_name": "alice",
                "email": None,
            },
            "permissions": ["audit.log.read", "iam.user.read"],
            "is_super_admin": False,
            "must_change_password": False,
            "password_policy": {
                "min_length": test_settings.password_min_length,
                "max_length": MAX_PASSWORD_LENGTH,
            },
        }

        root = await h.login_as("root", super_admin=True)
        body = (await root.client.get(ME_URL)).json()
        assert (body["is_super_admin"], body["permissions"]) == (True, sorted(PERMISSION_CODES))

        anonymous = await h.client().get(ME_URL)
        assert anonymous.status_code == HTTPStatus.UNAUTHORIZED
        assert anonymous.json()["code"] == "UNAUTHENTICATED"


# ---------------------------------------------------------------- 待改密 → 改密


async def test_pending_user_must_change_password_before_anything_else(
    test_settings: Settings,
) -> None:
    async with build_iam_app(router, probe_router, settings=test_settings) as h:
        user = await h.create_user("bob", password=PASSWORD, must_change_password=True)
        elsewhere = await h.login(user)  # 另一台设备上的会话
        client = h.client()
        login = await post_login(client, "bob", PASSWORD)
        assert login.json()["must_change_password"] is True
        [first] = session_cookies(login)

        me = await client.get(ME_URL)
        assert (me.status_code, me.json()["must_change_password"]) == (HTTPStatus.OK, True)
        blocked = await client.get(PROBE_URL)
        assert blocked.status_code == HTTPStatus.FORBIDDEN
        assert blocked.json()["code"] == "PASSWORD_CHANGE_REQUIRED"

        resp = await client.post(PASSWORD_URL, json=change(PASSWORD, NEW_PASSWORD))
        assert resp.status_code == HTTPStatus.NO_CONTENT
        [renewed] = session_cookies(resp)
        assert renewed.name == h.cookie_name
        assert renewed.value != first.value
        assert renewed.has("httponly")
        assert renewed.attrs["samesite"].lower() == "strict"
        assert renewed.attrs["path"] == "/"
        assert renewed.attrs["max-age"] == str(test_settings.session_ttl_seconds)

        # 当前浏览器拿新 Cookie 继续用，且已解除待改密
        assert (await client.get(PROBE_URL)).status_code == HTTPStatus.OK
        assert (await client.get(ME_URL)).json()["must_change_password"] is False
        # 其他会话（含改密前这个浏览器自己的旧会话）全部失效
        assert (await elsewhere.client.get(ME_URL)).status_code == HTTPStatus.UNAUTHORIZED
        assert await h.sessions.resolve_session(first.value) is None
        remaining = await h.sessions.list_user_sessions(user.id)
        assert [s.session_id for s in remaining] == [session_id_for_token(renewed.value)]

        current = await h.store.get_user(user.id)
        assert current is not None
        assert current.must_change_password is False
        assert h.store.password_changed_at(user.id) is not None
        assert current.password_hash is not None
        assert await verify_password(current.password_hash, NEW_PASSWORD)

        [row] = [r for r in h.audit.rows if r.action == "auth.password.change"]
        assert (row.outcome, row.category, row.actor_type) == ("success", "auth", "user")
        assert (row.actor_id, row.resource_type, row.resource_id) == (user.id, "user", user.id)
        assert row.summary == {"required": True, "revoked_sessions": 2}

        # 旧密码失效，新密码可登录
        assert (await post_login(h.client(), "bob", PASSWORD)).status_code == (
            HTTPStatus.UNAUTHORIZED
        )
        assert (await post_login(h.client(), "bob", NEW_PASSWORD)).status_code == HTTPStatus.OK


async def test_password_whitespace_is_kept_verbatim(test_settings: Settings) -> None:
    spaced = "  leading and trailing spaces  "
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        logged = await h.login(user)
        resp = await logged.client.post(PASSWORD_URL, json=change(PASSWORD, spaced))
        assert resp.status_code == HTTPStatus.NO_CONTENT
        trimmed = await post_login(h.client(), "alice", spaced.strip())
        assert trimmed.status_code == HTTPStatus.UNAUTHORIZED
        assert (await post_login(h.client(), "alice", spaced)).status_code == HTTPStatus.OK


# ---------------------------------------------------------------- 失败分支


async def test_wrong_current_password_changes_nothing(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        logged = await h.login(user)
        resp = await logged.client.post(PASSWORD_URL, json=change(WRONG_PASSWORD, NEW_PASSWORD))

        assert resp.status_code == HTTPStatus.BAD_REQUEST
        assert resp.json()["code"] == "INVALID_CURRENT_PASSWORD"
        assert session_cookies(resp) == []
        current = await h.store.get_user(user.id)
        assert current is not None
        assert current.password_hash == user.password_hash
        assert await h.sessions.resolve_session(logged.token) is not None
        [row] = h.audit.rows
        assert (row.action, row.outcome, row.error_code) == (
            "auth.password.change",
            "failure",
            "INVALID_CURRENT_PASSWORD",
        )
        assert row.actor_id == user.id


@pytest.mark.parametrize(
    ("new_password", "detail"),
    [
        pytest.param("too short", "密码至少需要 15 个字符", id="too-short"),
        pytest.param("ALICE.wonderland", "密码不能与用户名相同", id="same-as-username"),
        pytest.param("a" * 20, "密码不能全是同一个字符", id="single-char"),
        pytest.param("passwordpassword", "密码太常见，容易被猜到", id="weak"),
        pytest.param(PASSWORD, "新密码不能与当前密码相同", id="same-as-current"),
    ],
)
async def test_new_password_must_satisfy_policy(
    test_settings: Settings, new_password: str, detail: str
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user(LONG_USERNAME, password=PASSWORD)
        logged = await h.login(user)
        resp = await logged.client.post(PASSWORD_URL, json=change(PASSWORD, new_password))

        assert resp.status_code == HTTPStatus.BAD_REQUEST
        body = resp.json()
        assert (body["code"], body["detail"]) == ("PASSWORD_POLICY_VIOLATION", detail)
        current = await h.store.get_user(user.id)
        assert current is not None
        assert current.password_hash == user.password_hash
        assert await h.sessions.resolve_session(logged.token) is not None


async def test_repeated_password_attempts_are_rate_limited_per_user(
    test_settings: Settings,
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        alice = await h.create_user("alice", password=PASSWORD)
        logged = await h.login(alice)
        for _ in range(CHANGE_BUCKET_CAPACITY):
            resp = await logged.client.post(PASSWORD_URL, json=change(WRONG_PASSWORD, NEW_PASSWORD))
            assert resp.status_code == HTTPStatus.BAD_REQUEST

        # 桶空了：当前密码对了也不再校验
        limited = await logged.client.post(PASSWORD_URL, json=change(PASSWORD, NEW_PASSWORD))
        assert limited.status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert limited.json()["code"] == "TOO_MANY_ATTEMPTS"
        current = await h.store.get_user(alice.id)
        assert current is not None
        assert current.password_hash == alice.password_hash
        assert [row.error_code for row in h.audit.detached_rows] == ["TOO_MANY_ATTEMPTS"]

        # 按用户限流：别人不受影响
        bob = await h.login(await h.create_user("bob", password=PASSWORD))
        resp = await bob.client.post(PASSWORD_URL, json=change(PASSWORD, NEW_PASSWORD))
        assert resp.status_code == HTTPStatus.NO_CONTENT


async def test_password_change_requires_login(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        resp = await h.client().post(PASSWORD_URL, json=change(PASSWORD, NEW_PASSWORD))
        assert resp.status_code == HTTPStatus.UNAUTHORIZED
        assert h.audit.all_rows() == []


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(change("", NEW_PASSWORD), id="empty-current"),
        pytest.param(change(PASSWORD, "x" * (MAX_PASSWORD_LENGTH + 1)), id="new-too-long"),
        pytest.param({"current_password": PASSWORD}, id="missing-new"),
    ],
)
async def test_malformed_password_body_is_rejected(
    test_settings: Settings, payload: dict[str, str]
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        logged = await h.login(await h.create_user("alice", password=PASSWORD))
        resp = await logged.client.post(PASSWORD_URL, json=payload)
        assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        assert PASSWORD not in resp.text
