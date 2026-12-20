"""用户管理接口（设计 2.6、5.2）：列表与筛选、建号、查看、编辑、停用 / 启用 / 解锁、重置密码。

权限守卫、层级、本人、最后一个超级管理员见 tests/security/test_iam_users_rules.py；
删除与转移见 test_iam_users_delete_api.py，会话见 test_iam_users_sessions_api.py。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.iam.passwords import verify_password
from app.iam.permissions import SUPER_ADMIN_ROLE_ID
from app.iam.ports import UserPatch, UserRecord, UserStatus
from tests.helpers.iam_app import IamTestApp, build_iam_app
from tests.helpers.iam_users_support import (
    ROUTERS,
    USER_ADMIN,
    USERS_URL,
    bind,
    group_subject,
    new_group,
    new_role,
    rows_of,
    user_subject,
    user_url,
)

pytestmark = pytest.mark.unit

USER_OUT_FIELDS = {
    "id",
    "username",
    "display_name",
    "email",
    "status",
    "locked",
    "must_change_password",
    "is_super_admin",
    "last_login_at",
    "created_at",
    "groups",
    "roles",
}


@pytest.fixture
async def h(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    async with build_iam_app(*ROUTERS, settings=test_settings) as harness:
        yield harness


async def must_get(h: IamTestApp, user_id: str) -> UserRecord:
    user = await h.store.get_user(user_id)
    assert user is not None
    return user


# ---------------------------------------------------------------- 列表


async def test_list_returns_direct_groups_roles_and_lock_state(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    root = await new_group(h.store, "总部")
    team = await new_group(h.store, "平台", root.id)
    role = await new_role(h.store, "运营", "iam.user.read")
    bob = await h.create_user("bob", display_name="Bob", group_ids=[team.id])
    await bind(h.store, role.id, user_subject(bob.id))
    # 经部门获得的角色不算直接绑定，不出现在 roles 里
    builder = await new_role(h.store, "搭建", "knowledge.create")
    await bind(h.store, builder.id, group_subject(team.id))
    await h.create_user("root", super_admin=True)
    carol = await h.create_user("carol")
    soon = datetime.now(UTC) + timedelta(minutes=5)
    await h.store.update_user(bob.id, {"locked_until": soon, "email": "bob@example.com"})
    await h.store.update_user(carol.id, {"locked_until": datetime.now(UTC) - timedelta(seconds=1)})

    resp = await admin.client.get(USERS_URL)
    assert resp.status_code == HTTPStatus.OK
    body = resp.json()
    assert (body["total"], body["total_capped"], body["has_more"]) == (4, False, False)
    assert body["next_cursor"] is None
    items = {item["username"]: item for item in body["items"]}
    out = items["bob"]
    assert set(out) == USER_OUT_FIELDS
    assert out["groups"] == [{"id": team.id, "name": "平台"}]
    assert out["roles"] == [{"id": role.id, "name": "运营", "is_system": False}]
    assert (out["status"], out["locked"], out["email"]) == ("active", True, "bob@example.com")
    assert (out["is_super_admin"], out["must_change_password"]) == (False, False)
    assert items["carol"]["locked"] is False
    assert items["root"]["is_super_admin"] is True
    assert items["root"]["roles"] == [
        {"id": SUPER_ADMIN_ROLE_ID, "name": "超级管理员", "is_system": True}
    ]


async def test_list_loads_groups_and_roles_in_one_batch(
    h: IamTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    users = [await h.create_user(f"user{i}") for i in range(5)]
    calls: list[tuple[str, list[str]]] = []

    def spy(name: str) -> Callable[[list[str]], Awaitable[Any]]:
        original = getattr(h.store, name)

        async def wrapper(ids: list[str]) -> Any:
            calls.append((name, sorted(ids)))
            return await original(ids)

        return wrapper

    for name in ("list_groups_for_users", "list_user_roles"):
        monkeypatch.setattr(h.store, name, spy(name))
    resp = await admin.client.get(USERS_URL)
    assert resp.status_code == HTTPStatus.OK
    everyone = sorted([admin.user.id, *(user.id for user in users)])
    assert calls == [("list_groups_for_users", everyone), ("list_user_roles", everyone)]


FILTER_CASES = [
    pytest.param({"q": "ZHANG"}, {"alice"}, id="q-ignores-case"),
    pytest.param({"q": "bob@"}, {"bob"}, id="q-matches-email"),
    pytest.param({"status": "disabled"}, {"carol"}, id="status"),
    pytest.param({"group_id": "@root"}, {"alice", "bob"}, id="group-includes-descendants"),
    pytest.param(
        {"group_id": "@root", "include_descendants": "false"}, {"alice"}, id="group-direct-only"
    ),
    pytest.param({"group_id": "@child"}, {"bob"}, id="child-group"),
    pytest.param({"role_id": "@role"}, {"bob"}, id="role-direct-binding-only"),
    pytest.param({"group_id": "grp_missing"}, set(), id="unknown-group-is-empty"),
    pytest.param({"status": "active", "group_id": "@root"}, {"alice", "bob"}, id="combined"),
]


@pytest.mark.parametrize(("params", "expected"), FILTER_CASES)
async def test_list_filters(h: IamTestApp, params: dict[str, str], expected: set[str]) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    root = await new_group(h.store, "总部")
    child = await new_group(h.store, "研发", root.id)
    role = await new_role(h.store, "搭建", "knowledge.create")
    await h.create_user("alice", display_name="Alice Zhang", group_ids=[root.id])
    bob = await h.create_user("bob", group_ids=[child.id])
    carol = await h.create_user("carol")
    await h.store.update_user(bob.id, {"email": "bob@example.com"})
    await h.store.update_user(carol.id, {"status": UserStatus.DISABLED})
    await bind(h.store, role.id, user_subject(bob.id))
    await bind(h.store, role.id, group_subject(root.id))
    placeholders = {"@root": root.id, "@child": child.id, "@role": role.id}
    query = {key: placeholders.get(value, value) for key, value in params.items()}

    body = (await admin.client.get(USERS_URL, params=query)).json()
    names = {item["username"] for item in body["items"]} - {"admin"}
    assert names == expected
    assert body["total"] == len(body["items"])


async def test_list_pages_newest_first_without_repeats(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    records = [admin.user, *[await h.create_user(f"user{i}") for i in range(4)]]
    expected = [u.id for u in sorted(records, key=lambda u: (u.created_at, u.id), reverse=True)]

    pages: list[dict[str, Any]] = []
    params: dict[str, Any] = {"limit": 2}
    while True:
        page = (await admin.client.get(USERS_URL, params=params)).json()
        pages.append(page)
        if not page["has_more"]:
            break
        params = {"limit": 2, "cursor": page["next_cursor"]}
    assert [item["id"] for page in pages for item in page["items"]] == expected
    assert [page["has_more"] for page in pages] == [True, True, False]
    assert all(page["total"] == len(expected) for page in pages)
    assert pages[-1]["next_cursor"] is None


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"cursor": "!!!"}, HTTPStatus.BAD_REQUEST),
        ({"limit": "0"}, HTTPStatus.UNPROCESSABLE_ENTITY),
        ({"limit": "101"}, HTTPStatus.UNPROCESSABLE_ENTITY),
        ({"status": "deleted"}, HTTPStatus.UNPROCESSABLE_ENTITY),
        ({"q": "x" * 129}, HTTPStatus.UNPROCESSABLE_ENTITY),
    ],
)
async def test_list_rejects_bad_params(
    h: IamTestApp, params: dict[str, str], status: HTTPStatus
) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    resp = await admin.client.get(USERS_URL, params=params)
    assert resp.status_code == status
    if status == HTTPStatus.BAD_REQUEST:
        assert resp.json()["code"] == "INVALID_CURSOR"


# ---------------------------------------------------------------- 建号


async def test_create_normalizes_username_and_returns_initial_password_once(
    h: IamTestApp,
) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    team = await new_group(h.store, "平台")
    payload = {
        "username": "  Alice.W ",
        "display_name": " 张三 ",
        "email": "zhang@example.com",
        "group_ids": [team.id, team.id],
    }
    resp = await admin.client.post(USERS_URL, json=payload)
    assert resp.status_code == HTTPStatus.CREATED
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    out, initial_password = body["user"], body["initial_password"]
    assert set(body) == {"user", "initial_password"}
    assert (out["username"], out["display_name"], out["email"]) == (
        "alice.w",
        "张三",
        "zhang@example.com",
    )
    assert out["must_change_password"] is True
    assert out["groups"] == [{"id": team.id, "name": "平台"}]
    assert len(initial_password) >= h.settings.password_min_length

    stored = await must_get(h, out["id"])
    assert stored.password_hash is not None
    assert await verify_password(stored.password_hash, initial_password)
    [row] = rows_of(h.audit, "iam.user.create")
    assert (row.category, row.resource_type, row.resource_id, row.resource_name) == (
        "iam",
        "user",
        out["id"],
        "张三",
    )
    assert row.summary == {"username": "alice.w", "group_ids": [team.id]}
    assert (row.actor_id, row.actor_name) == (admin.user.id, "admin")


@pytest.mark.parametrize(
    "username",
    ["ab", "-abc", ".abc", "ab c", "张三丰", "a" * 65, "abc!", "", "   "],
)
async def test_create_rejects_invalid_username(h: IamTestApp, username: str) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    resp = await admin.client.post(USERS_URL, json={"username": username, "display_name": "x"})
    assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert h.audit.rows == []


@pytest.mark.parametrize("username", ["abc", "a" * 64, "0.a_b-c", "ABC"])
async def test_create_accepts_username_boundaries(h: IamTestApp, username: str) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    resp = await admin.client.post(USERS_URL, json={"username": username, "display_name": "x"})
    assert resp.status_code == HTTPStatus.CREATED
    assert resp.json()["user"]["username"] == username.lower()


async def test_create_duplicate_username_is_409(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    await h.create_user("alice")
    resp = await admin.client.post(USERS_URL, json={"username": " ALICE", "display_name": "A"})
    assert resp.status_code == HTTPStatus.CONFLICT
    assert resp.json()["code"] == "USERNAME_TAKEN"
    assert h.audit.rows == []


async def test_create_with_unknown_group_is_404_and_creates_nothing(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    team = await new_group(h.store, "平台")
    payload = {"username": "alice", "display_name": "A", "group_ids": [team.id, "grp_missing"]}
    resp = await admin.client.post(USERS_URL, json=payload)
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert resp.json()["code"] == "GROUP_NOT_FOUND"
    assert "grp_missing" in resp.json()["detail"]
    assert await h.store.get_user_by_username("alice") is None


@pytest.mark.parametrize(("email", "expected"), [("", None), ("  ", None), (None, None)])
async def test_create_blank_email_is_none(
    h: IamTestApp, email: str | None, expected: str | None
) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    payload = {"username": "alice", "display_name": "A", "email": email}
    resp = await admin.client.post(USERS_URL, json=payload)
    assert resp.status_code == HTTPStatus.CREATED
    assert resp.json()["user"]["email"] is expected


@pytest.mark.parametrize(
    "payload",
    [
        {"username": "alice", "display_name": "A", "email": "not-an-email"},
        {"username": "alice", "display_name": ""},
        {"username": "alice", "display_name": "x" * 129},
        {"username": "alice"},
    ],
)
async def test_create_rejects_invalid_fields(h: IamTestApp, payload: dict[str, Any]) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    resp = await admin.client.post(USERS_URL, json=payload)
    assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


# ---------------------------------------------------------------- 查看与编辑


async def test_get_user_and_deleted_user_is_404(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    bob = await h.create_user("bob")
    resp = await admin.client.get(user_url(bob.id))
    assert resp.status_code == HTTPStatus.OK
    assert resp.json()["id"] == bob.id
    await h.store.soft_delete_user(bob.id, datetime.now(UTC))
    resp = await admin.client.get(user_url(bob.id))
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert resp.json()["code"] == "USER_NOT_FOUND"


async def test_patch_updates_profile_and_replaces_groups(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    old = await new_group(h.store, "市场")
    new = await new_group(h.store, "研发")
    bob = await h.create_user("bob", display_name="Bob", group_ids=[old.id])
    await h.store.update_user(bob.id, {"email": "bob@old.example"})
    payload = {"display_name": "鲍勃", "email": "bob@new.example", "group_ids": [new.id]}
    resp = await admin.client.patch(user_url(bob.id), json=payload)
    assert resp.status_code == HTTPStatus.OK
    body = resp.json()
    assert (body["display_name"], body["email"]) == ("鲍勃", "bob@new.example")
    assert body["groups"] == [{"id": new.id, "name": "研发"}]
    assert await h.store.list_user_group_ids(bob.id) == {new.id}
    [row] = rows_of(h.audit, "iam.user.update")
    assert row.resource_name == "鲍勃"
    assert row.summary == {
        "fields": ["display_name", "email", "group_ids"],
        "before": {
            "display_name": "Bob",
            "email": "bob@old.example",
            "group_ids": [old.id],
        },
        "after": {"display_name": "鲍勃", "email": "bob@new.example", "group_ids": [new.id]},
    }


async def test_patch_only_touches_given_fields(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    team = await new_group(h.store, "研发")
    bob = await h.create_user("bob", display_name="Bob", group_ids=[team.id])
    await h.store.update_user(bob.id, {"email": "bob@example.com"})

    resp = await admin.client.patch(user_url(bob.id), json={"display_name": "Bobby"})
    assert resp.json()["email"] == "bob@example.com"
    assert resp.json()["groups"] == [{"id": team.id, "name": "研发"}]
    # email 显式传 null 才清空；group_ids 传 null 视为不改
    resp = await admin.client.patch(user_url(bob.id), json={"email": None, "group_ids": None})
    assert (resp.json()["email"], resp.json()["display_name"]) == (None, "Bobby")
    assert await h.store.list_user_group_ids(bob.id) == {team.id}
    resp = await admin.client.patch(user_url(bob.id), json={"group_ids": []})
    assert resp.json()["groups"] == []
    actions = [row.summary["fields"] for row in rows_of(h.audit, "iam.user.update")]
    assert actions == [["display_name"], ["email"], ["group_ids"]]


async def test_patch_without_changes_writes_no_audit(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    team = await new_group(h.store, "研发")
    bob = await h.create_user("bob", display_name="Bob", group_ids=[team.id])
    payload = {"display_name": "Bob", "group_ids": [team.id]}
    resp = await admin.client.patch(user_url(bob.id), json=payload)
    assert resp.status_code == HTTPStatus.OK
    assert h.audit.rows == []


async def test_patch_with_unknown_group_is_404_and_changes_nothing(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    bob = await h.create_user("bob", display_name="Bob")
    payload = {"display_name": "Bobby", "group_ids": ["grp_missing"]}
    resp = await admin.client.patch(user_url(bob.id), json=payload)
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert resp.json()["code"] == "GROUP_NOT_FOUND"
    assert (await must_get(h, bob.id)).display_name == "Bob"
    assert h.audit.rows == []


async def test_patch_missing_user_is_404(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    resp = await admin.client.patch(user_url("usr_missing"), json={"display_name": "x"})
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert resp.json()["code"] == "USER_NOT_FOUND"


# ---------------------------------------------------------------- 停用、启用、解锁


async def test_disable_revokes_sessions_and_is_idempotent(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    bob = await h.login_as("bob", permissions={"iam.user.read"})
    assert (await bob.client.get(user_url(bob.user.id))).status_code == HTTPStatus.OK

    resp = await admin.client.post(user_url(bob.user.id, "disable"))
    assert resp.status_code == HTTPStatus.OK
    assert resp.json()["status"] == "disabled"
    assert (await must_get(h, bob.user.id)).status == UserStatus.DISABLED
    assert await h.sessions.list_user_sessions(bob.user.id) == []
    assert (await bob.client.get(user_url(bob.user.id))).status_code == HTTPStatus.UNAUTHORIZED
    [row] = rows_of(h.audit, "iam.user.disable")
    assert row.summary == {
        "fields": ["status"],
        "before": {"status": "active"},
        "after": {"status": "disabled"},
        "revoked_sessions": 1,
    }
    resp = await admin.client.post(user_url(bob.user.id, "disable"))
    assert resp.status_code == HTTPStatus.OK
    assert len(rows_of(h.audit, "iam.user.disable")) == 1


async def test_disable_writes_status_before_revoking_sessions(
    h: IamTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """先改状态再清会话：清会话时库里已是停用，并发的登录占名额时读到的就是停用。"""
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    bob = await h.login_as("bob", permissions={"iam.user.read"})
    revoke = h.sessions.revoke_user_sessions
    seen: list[UserStatus] = []

    async def spy(user_id: str, *, except_session_id: str | None = None) -> int:
        seen.append((await must_get(h, user_id)).status)
        return await revoke(user_id, except_session_id=except_session_id)

    monkeypatch.setattr(h.sessions, "revoke_user_sessions", spy)
    resp = await admin.client.post(user_url(bob.user.id, "disable"))
    assert resp.status_code == HTTPStatus.OK
    assert seen == [UserStatus.DISABLED]


async def test_enable_clears_failures_and_lock(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    bob = await h.create_user("bob")
    locked_until = datetime.now(UTC) + timedelta(minutes=10)
    patch: UserPatch = {
        "status": UserStatus.DISABLED,
        "failed_login_count": 4,
        "locked_until": locked_until,
    }
    await h.store.update_user(bob.id, patch)

    resp = await admin.client.post(user_url(bob.id, "enable"))
    assert resp.status_code == HTTPStatus.OK
    assert (resp.json()["status"], resp.json()["locked"]) == ("active", False)
    stored = await must_get(h, bob.id)
    assert (stored.failed_login_count, stored.locked_until) == (0, None)
    [row] = rows_of(h.audit, "iam.user.enable")
    assert row.summary["fields"] == ["failed_login_count", "locked_until", "status"]
    assert row.summary["before"]["locked_until"] == locked_until.isoformat()
    assert row.summary["after"] == {
        "failed_login_count": 0,
        "locked_until": None,
        "status": "active",
    }


async def test_unlock_clears_lock_only_once(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    bob = await h.create_user("bob")
    locked_until = datetime.now(UTC) + timedelta(minutes=10)
    await h.store.update_user(bob.id, {"failed_login_count": 3, "locked_until": locked_until})

    resp = await admin.client.post(user_url(bob.id, "unlock"))
    assert resp.status_code == HTTPStatus.OK
    assert (resp.json()["locked"], resp.json()["status"]) == (False, "active")
    stored = await must_get(h, bob.id)
    assert (stored.failed_login_count, stored.locked_until) == (0, None)
    await admin.client.post(user_url(bob.id, "unlock"))
    [row] = rows_of(h.audit, "iam.user.unlock")
    assert row.summary["fields"] == ["failed_login_count", "locked_until"]


async def test_status_changes_on_missing_user_are_404(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    for action in ("disable", "enable", "unlock", "reset-password"):
        resp = await admin.client.post(user_url("usr_missing", action))
        assert resp.status_code == HTTPStatus.NOT_FOUND, action


# ---------------------------------------------------------------- 重置密码


async def test_reset_password_forces_change_unlocks_and_revokes_sessions(h: IamTestApp) -> None:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    bob = await h.login_as("bob", permissions={"iam.user.read"})
    locked_until = datetime.now(UTC) + timedelta(minutes=10)
    await h.store.update_user(bob.user.id, {"failed_login_count": 5, "locked_until": locked_until})
    before = await must_get(h, bob.user.id)

    resp = await admin.client.post(user_url(bob.user.id, "reset-password"))
    assert resp.status_code == HTTPStatus.OK
    assert resp.headers["cache-control"] == "no-store"
    initial_password = resp.json()["initial_password"]
    assert set(resp.json()) == {"initial_password"}
    stored = await must_get(h, bob.user.id)
    assert stored.password_hash not in (None, before.password_hash)
    assert stored.password_hash is not None
    assert await verify_password(stored.password_hash, initial_password)
    assert stored.must_change_password is True
    assert (stored.failed_login_count, stored.locked_until) == (0, None)
    assert h.store.password_changed_at(bob.user.id) is not None
    assert (await bob.client.get(user_url(bob.user.id))).status_code == HTTPStatus.UNAUTHORIZED
    [row] = rows_of(h.audit, "iam.user.reset_password")
    assert row.summary == {
        "fields": ["password", "must_change_password"],
        "was_locked": True,
        "revoked_sessions": 1,
    }
