"""用户会话管理（设计 5.2）：查看、下线单个、全部下线；current 标记与归属校验。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest

from app.core.config import Settings
from tests.helpers.iam_app import TEST_CLIENT_IP, TEST_USER_AGENT, IamTestApp, build_iam_app
from tests.helpers.iam_users_support import ROUTERS, USER_ADMIN, rows_of, user_url

pytestmark = pytest.mark.unit

SESSION_FIELDS = {"session_id", "created_at", "last_seen_at", "ip", "user_agent", "current"}


@pytest.fixture
async def h(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    async with build_iam_app(*ROUTERS, settings=test_settings) as harness:
        yield harness


async def test_list_sessions_marks_only_the_requests_own_session(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    second = await h.login(admin.user)
    bob = await h.login_as("bob")

    resp = await admin.client.get(user_url(admin.user.id, "sessions"))
    assert resp.status_code == HTTPStatus.OK
    sessions = {s["session_id"]: s for s in resp.json()}
    assert set(sessions) == {admin.session_id, second.session_id}
    assert set(sessions[admin.session_id]) == SESSION_FIELDS
    assert sessions[admin.session_id]["current"] is True
    assert sessions[second.session_id]["current"] is False
    assert (sessions[admin.session_id]["ip"], sessions[admin.session_id]["user_agent"]) == (
        TEST_CLIENT_IP,
        TEST_USER_AGENT,
    )
    # 看别人的会话时没有哪个是「当前」
    others = (await admin.client.get(user_url(bob.user.id, "sessions"))).json()
    assert [(s["session_id"], s["current"]) for s in others] == [(bob.session_id, False)]


async def test_revoke_one_session(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    bob = await h.login_as("bob")
    bob_phone = await h.login(bob.user)

    resp = await admin.client.delete(user_url(bob.user.id, "sessions", bob.session_id))
    assert resp.status_code == HTTPStatus.NO_CONTENT
    assert resp.content == b""
    remaining = await h.sessions.list_user_sessions(bob.user.id)
    assert [s.session_id for s in remaining] == [bob_phone.session_id]
    [row] = rows_of(h.audit, "iam.session.revoke")
    assert (row.resource_type, row.resource_id) == ("user", bob.user.id)
    # 审计里只留前 8 位，完整会话 id 不落库
    assert len(bob.session_id) > 8
    assert row.summary == {"session_id": bob.session_id[:8]}


async def test_revoke_session_of_another_user_is_404(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    bob = await h.login_as("bob")
    carol = await h.login_as("carol")

    # 会话 id 存在，但不属于路径上的用户：按不存在处理，也不能把它下线
    resp = await admin.client.delete(user_url(bob.user.id, "sessions", carol.session_id))
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert resp.json()["code"] == "SESSION_NOT_FOUND"
    assert len(await h.sessions.list_user_sessions(carol.user.id)) == 1
    resp = await admin.client.delete(user_url(bob.user.id, "sessions", "nonexistent"))
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert rows_of(h.audit, "iam.session.revoke") == []


async def test_revoke_all_of_another_user(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    bob = await h.login_as("bob")
    await h.login(bob.user)

    resp = await admin.client.delete(user_url(bob.user.id, "sessions"))
    assert resp.status_code == HTTPStatus.NO_CONTENT
    assert await h.sessions.list_user_sessions(bob.user.id) == []
    assert (await bob.client.get(user_url(bob.user.id))).status_code == HTTPStatus.UNAUTHORIZED
    [row] = rows_of(h.audit, "iam.session.revoke")
    assert row.summary == {"scope": "all", "revoked_sessions": 2, "kept_current": False}


async def test_revoke_all_of_self_keeps_current_session(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    laptop = await h.login(admin.user)
    phone = await h.login(admin.user)

    resp = await admin.client.delete(user_url(admin.user.id, "sessions"))
    assert resp.status_code == HTTPStatus.NO_CONTENT
    remaining = await h.sessions.list_user_sessions(admin.user.id)
    assert [s.session_id for s in remaining] == [admin.session_id]
    resp = await admin.client.get(user_url(admin.user.id, "sessions"))
    assert resp.status_code == HTTPStatus.OK
    for other in (laptop, phone):
        resp = await other.client.get(user_url(admin.user.id, "sessions"))
        assert resp.status_code == HTTPStatus.UNAUTHORIZED
    [row] = rows_of(h.audit, "iam.session.revoke")
    assert row.summary == {"scope": "all", "revoked_sessions": 2, "kept_current": True}


async def test_revoke_own_current_session_logs_out(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    resp = await admin.client.delete(user_url(admin.user.id, "sessions", admin.session_id))
    assert resp.status_code == HTTPStatus.NO_CONTENT
    resp = await admin.client.get(user_url(admin.user.id, "sessions"))
    assert resp.status_code == HTTPStatus.UNAUTHORIZED


async def test_sessions_of_missing_user_are_404(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    for method, path in (
        ("GET", user_url("usr_missing", "sessions")),
        ("DELETE", user_url("usr_missing", "sessions")),
        ("DELETE", user_url("usr_missing", "sessions", "abc")),
    ):
        resp = await admin.client.request(method, path)
        assert resp.status_code == HTTPStatus.NOT_FOUND, path
        assert resp.json()["code"] == "USER_NOT_FOUND"
