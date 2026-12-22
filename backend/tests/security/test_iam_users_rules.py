"""用户、部门、选人接口的安全规则（设计 2.5、2.6、2.7、5.2、5.3）。

- 每个接口：未登录 401；缺权限码 403 并记拒绝审计；只持有设计表里那一个权限码就能成功；
- 守卫先于参数校验执行：没权限的人拿不到 422 来探测接口；
- 层级：非超级管理员管不了超级管理员，也管不了权限比自己多的人（含经部门获得的权限）；
- 本人：不能停用、删除、重置自己，不能改自己的部门（部门可能带授权）；
- 最后一个启用中的超级管理员不能被停用或删除（并发互相停用时由加锁后的重新计数兜住）；
- 停用、重置密码后旧 Cookie 立即 401；初始密码不进审计、不进日志。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from app.core.config import Settings
from app.iam.deps import guard_label
from app.iam.permissions import SUPER_ADMIN_ROLE_ID
from app.iam.ports import UserStatus
from tests.helpers.iam_app import IamTestApp, LoggedIn, build_iam_app
from tests.helpers.iam_users_support import (
    BASE_URL,
    GROUP_ADMIN,
    ROUTERS,
    USER_ADMIN,
    USERS_URL,
    bind,
    denials,
    group_subject,
    new_group,
    new_role,
    user_subject,
    user_url,
)

pytestmark = pytest.mark.security

ALL_CODES = USER_ADMIN | GROUP_ADMIN | {"iam.directory.read"}


@dataclass(frozen=True)
class Endpoint:
    method: str
    path: str  # {user}、{session}、{group}、{empty}、{outsider} 在测试里换成真实 id
    permission: str
    ok: HTTPStatus
    body: dict[str, Any] | None = None
    params: dict[str, str] = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.method} {self.path}"


# 设计 5.2、5.3 的接口表：方法、路径、权限码，加上一个能成功的请求
ENDPOINTS = [
    Endpoint("GET", "/users", "iam.user.read", HTTPStatus.OK),
    Endpoint(
        "POST",
        "/users",
        "iam.user.create",
        HTTPStatus.CREATED,
        body={"username": "newbie", "display_name": "新人"},
    ),
    Endpoint("GET", "/users/{user}", "iam.user.read", HTTPStatus.OK),
    Endpoint(
        "PATCH", "/users/{user}", "iam.user.update", HTTPStatus.OK, body={"display_name": "改名"}
    ),
    Endpoint("POST", "/users/{user}/disable", "iam.user.disable", HTTPStatus.OK),
    Endpoint("POST", "/users/{user}/enable", "iam.user.disable", HTTPStatus.OK),
    Endpoint("POST", "/users/{user}/unlock", "iam.user.disable", HTTPStatus.OK),
    Endpoint("POST", "/users/{user}/reset-password", "iam.user.reset_password", HTTPStatus.OK),
    Endpoint("DELETE", "/users/{user}", "iam.user.delete", HTTPStatus.NO_CONTENT),
    Endpoint("GET", "/users/{user}/sessions", "iam.session.read", HTTPStatus.OK),
    Endpoint(
        "DELETE", "/users/{user}/sessions/{session}", "iam.session.revoke", HTTPStatus.NO_CONTENT
    ),
    Endpoint("DELETE", "/users/{user}/sessions", "iam.session.revoke", HTTPStatus.NO_CONTENT),
    Endpoint(
        "GET", "/directory/search", "iam.directory.read", HTTPStatus.OK, params={"q": "target"}
    ),
    Endpoint("GET", "/groups", "iam.group.read", HTTPStatus.OK),
    Endpoint("POST", "/groups", "iam.group.manage", HTTPStatus.CREATED, body={"name": "新部门"}),
    Endpoint("PATCH", "/groups/{group}", "iam.group.manage", HTTPStatus.OK, body={"name": "改名"}),
    Endpoint("DELETE", "/groups/{empty}", "iam.group.manage", HTTPStatus.NO_CONTENT),
    Endpoint("GET", "/groups/{group}/members", "iam.group.read", HTTPStatus.OK),
    Endpoint(
        "POST",
        "/groups/{group}/members",
        "iam.group.manage",
        HTTPStatus.NO_CONTENT,
        body={"user_ids": ["{outsider}"]},
    ),
    Endpoint("DELETE", "/groups/{group}/members/{user}", "iam.group.manage", HTTPStatus.NO_CONTENT),
]

# 只要求登录、不挂权限码的接口（设计 5.2：按 id 批量查姓名，只返回姓名和用户名）
LOGIN_ONLY = {("GET", f"{BASE_URL}/directory/users")}

# 针对目标账号的写操作与会话接口：都要过层级检查
MANAGED: list[tuple[str, str, dict[str, Any] | None]] = [
    ("PATCH", "", {"display_name": "改名"}),
    ("POST", "/disable", None),
    ("POST", "/enable", None),
    ("POST", "/unlock", None),
    ("POST", "/reset-password", None),
    ("DELETE", "", None),
    ("GET", "/sessions", None),
    ("DELETE", "/sessions", None),
    ("DELETE", "/sessions/{session}", None),
]


@dataclass
class World:
    """每个测试一份：被操作的用户（已登录）、他所在的部门、一个空部门、一个部门外的人。"""

    target: LoggedIn
    group_id: str
    empty_group_id: str
    outsider_id: str

    def fill(self, text: str) -> str:
        return (
            text.replace("{user}", self.target.user.id)
            .replace("{session}", self.target.session_id)
            .replace("{group}", self.group_id)
            .replace("{empty}", self.empty_group_id)
            .replace("{outsider}", self.outsider_id)
        )

    def body(self, endpoint: Endpoint) -> dict[str, Any] | None:
        if endpoint.body is None:
            return None
        return {
            key: [self.fill(v) for v in value] if isinstance(value, list) else value
            for key, value in endpoint.body.items()
        }


@pytest.fixture
async def h(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    async with build_iam_app(*ROUTERS, settings=test_settings) as harness:
        yield harness


@pytest.fixture
async def world(h: IamTestApp) -> World:
    group = await new_group(h.store, "研发")
    empty = await new_group(h.store, "空部门")
    target = await h.login_as("target", group_ids=[group.id])
    outsider = await h.create_user("outsider")
    return World(target, group.id, empty.id, outsider.id)


async def call(client: httpx.AsyncClient, world: World, endpoint: Endpoint) -> httpx.Response:
    return await client.request(
        endpoint.method,
        BASE_URL + world.fill(endpoint.path),
        json=world.body(endpoint),
        params=endpoint.params,
    )


# ---------------------------------------------------------------- 守卫


def _permission_labels(dependant: Dependant) -> set[str]:
    """依赖树里的权限码守卫（登录守卫 authenticated 是 PrincipalDep 自带的，这里不看）。"""
    labels: set[str] = set()
    pending = [dependant]
    while pending:
        current = pending.pop()
        label = guard_label(current.call) if current.call is not None else None
        if label is not None and label.startswith("permission:"):
            labels.add(label)
        pending.extend(current.dependencies)
    return labels


def _route_key(method: str, path: str) -> tuple[str, str]:
    for name, short in (("user_id", "user"), ("group_id", "group"), ("session_id", "session")):
        path = path.replace(f"{{{name}}}", f"{{{short}}}")
    return method, path


def test_routes_match_design_table_and_carry_exactly_that_guard() -> None:
    # 只遍历这三个路由自己的 routes：include 进应用后 app.routes 里是包装对象
    routes = {
        _route_key(method, route.path): route
        for router in ROUTERS
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
    }
    expected = {
        (e.method, BASE_URL + e.path.replace("{empty}", "{group}")): e.permission for e in ENDPOINTS
    }
    for key in LOGIN_ONLY:
        assert _permission_labels(routes.pop(key).dependant) == set(), key
    assert sorted(routes) == sorted(expected)
    for key, route in routes.items():
        label = f"permission:{expected[key]}"
        assert _permission_labels(route.dependant) == {label}, key
        # 守卫是路由级依赖，排在参数和请求体之前
        first = route.dependant.dependencies[0].call
        assert first is not None
        assert guard_label(first) == label, key


@pytest.mark.parametrize("endpoint", ENDPOINTS, ids=str)
async def test_logged_out_is_401(h: IamTestApp, world: World, endpoint: Endpoint) -> None:
    resp = await call(h.client(), world, endpoint)
    assert resp.status_code == HTTPStatus.UNAUTHORIZED
    assert h.audit.rows == []


@pytest.mark.parametrize("endpoint", ENDPOINTS, ids=str)
async def test_missing_permission_is_403_and_audited(
    h: IamTestApp, world: World, endpoint: Endpoint
) -> None:
    actor = await h.login_as("actor", permissions=ALL_CODES - {endpoint.permission})
    resp = await call(actor.client, world, endpoint)
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert resp.json()["code"] == "PERMISSION_DENIED"
    [denial] = denials(h.audit)
    assert (denial.actor_id, denial.error_code, denial.outcome) == (
        actor.user.id,
        "PERMISSION_DENIED",
        "denied",
    )
    assert denial.summary["permission"] == endpoint.permission
    assert h.audit.rows == []
    assert await h.store.get_user(world.target.user.id) == world.target.user
    assert await h.sessions.list_user_sessions(world.target.user.id) != []


@pytest.mark.parametrize("endpoint", ENDPOINTS, ids=str)
async def test_the_one_design_permission_is_enough(
    h: IamTestApp, world: World, endpoint: Endpoint
) -> None:
    actor = await h.login_as("actor", permissions={endpoint.permission})
    resp = await call(actor.client, world, endpoint)
    assert resp.status_code == endpoint.ok, resp.text


async def test_guard_runs_before_body_validation(h: IamTestApp) -> None:
    bad = {"username": "", "group_ids": "x"}
    assert (await h.client().post(USERS_URL, json=bad)).status_code == HTTPStatus.UNAUTHORIZED
    actor = await h.login_as("actor", permissions={"iam.user.read"})
    resp = await actor.client.post(USERS_URL, json=bad)
    assert resp.status_code == HTTPStatus.FORBIDDEN
    resp = await actor.client.patch(user_url("x" * 200), json=bad)
    assert resp.status_code == HTTPStatus.FORBIDDEN


# ---------------------------------------------------------------- 层级


async def assert_outranked(h: IamTestApp, actor: LoggedIn, world: World) -> None:
    target_id = world.target.user.id
    before = await h.store.get_user(target_id)
    for method, suffix, body in MANAGED:
        resp = await actor.client.request(
            method, user_url(target_id) + world.fill(suffix), json=body
        )
        assert resp.status_code == HTTPStatus.FORBIDDEN, (method, suffix)
        assert resp.json()["code"] == "TARGET_OUTRANKS_ACTOR", (method, suffix)
    assert await h.store.get_user(target_id) == before
    assert len(await h.sessions.list_user_sessions(target_id)) == 1
    assert h.audit.rows == []
    rows = denials(h.audit)
    assert {(r.error_code, r.resource_type, r.resource_id) for r in rows} == {
        ("TARGET_OUTRANKS_ACTOR", "user", target_id)
    }
    # 每个接口各留一条（同一人、同一接口、同一目标一分钟内只记一条）
    assert len(rows) == len(MANAGED)


async def test_non_super_admin_cannot_manage_super_admin(h: IamTestApp, world: World) -> None:
    await bind(h.store, SUPER_ADMIN_ROLE_ID, user_subject(world.target.user.id))
    actor = await h.login_as("actor", permissions=ALL_CODES)
    await assert_outranked(h, actor, world)


async def test_cannot_manage_user_with_more_permissions(h: IamTestApp, world: World) -> None:
    role = await new_role(h.store, "角色管理", "iam.role.manage")
    await bind(h.store, role.id, user_subject(world.target.user.id))
    actor = await h.login_as("actor", permissions=ALL_CODES)
    await assert_outranked(h, actor, world)


async def test_permissions_via_group_count_for_hierarchy(h: IamTestApp, world: World) -> None:
    # 目标多出来的权限来自他所在部门的角色，同样算「比你高」。部门角色只认可授予部门的码，
    # 所以这里用 knowledge.create（只能给个人的码经部门不生效，见 test_iam_groups_rules）
    role = await new_role(h.store, "部门角色", "knowledge.create")
    await bind(h.store, role.id, group_subject(world.group_id))
    actor = await h.login_as("actor", permissions=ALL_CODES)
    await assert_outranked(h, actor, world)


async def test_can_manage_user_with_subset_of_permissions(h: IamTestApp, world: World) -> None:
    role = await new_role(h.store, "只读", "iam.user.read", "iam.group.read")
    await bind(h.store, role.id, user_subject(world.target.user.id))
    actor = await h.login_as("actor", permissions=ALL_CODES)
    resp = await actor.client.post(user_url(world.target.user.id, "disable"))
    assert resp.status_code == HTTPStatus.OK
    assert denials(h.audit) == []


async def test_super_admin_can_manage_another_super_admin(h: IamTestApp) -> None:
    actor = await h.login_as("root", super_admin=True)
    other = await h.login_as("root2", super_admin=True)
    resp = await actor.client.post(user_url(other.user.id, "disable"))
    assert resp.status_code == HTTPStatus.OK
    assert (await other.client.get(USERS_URL)).status_code == HTTPStatus.UNAUTHORIZED


# ---------------------------------------------------------------- 本人


@pytest.mark.parametrize(
    ("method", "suffix"), [("POST", "/disable"), ("POST", "/reset-password"), ("DELETE", "")]
)
async def test_cannot_disable_reset_or_delete_self(h: IamTestApp, method: str, suffix: str) -> None:
    actor = await h.login_as("root", super_admin=True)
    await h.login_as("root2", super_admin=True)
    before = await h.store.get_user(actor.user.id)
    resp = await actor.client.request(method, user_url(actor.user.id) + suffix)
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert resp.json()["code"] == "SELF_MODIFICATION_FORBIDDEN"
    assert await h.store.get_user(actor.user.id) == before
    [denial] = denials(h.audit)
    assert (denial.resource_type, denial.resource_id) == ("user", actor.user.id)
    assert h.audit.rows == []
    assert (await actor.client.get(USERS_URL)).status_code == HTTPStatus.OK


async def test_cannot_change_own_groups_but_can_edit_own_profile(h: IamTestApp) -> None:
    group = await new_group(h.store, "管理组")
    role = await new_role(h.store, "管理组角色", "iam.role.manage")
    await bind(h.store, role.id, group_subject(group.id))
    actor = await h.login_as("actor", permissions=USER_ADMIN)

    payload = {"display_name": "新名字", "group_ids": [group.id]}
    resp = await actor.client.patch(user_url(actor.user.id), json=payload)
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert resp.json()["code"] == "SELF_MODIFICATION_FORBIDDEN"
    assert await h.store.list_user_group_ids(actor.user.id) == frozenset()
    stored = await h.store.get_user(actor.user.id)
    assert stored is not None
    assert stored.display_name == "actor"
    [denial] = denials(h.audit)
    assert (denial.resource_type, denial.resource_id) == ("user", actor.user.id)
    assert denial.summary["field"] == "group_ids"

    resp = await actor.client.patch(user_url(actor.user.id), json={"display_name": "新名字"})
    assert resp.status_code == HTTPStatus.OK
    assert resp.json()["display_name"] == "新名字"
    # 部门不变时带上 group_ids 也可以
    resp = await actor.client.patch(user_url(actor.user.id), json={"group_ids": []})
    assert resp.status_code == HTTPStatus.OK


async def test_can_view_and_revoke_own_other_sessions(h: IamTestApp) -> None:
    actor = await h.login_as("actor", permissions=USER_ADMIN)
    phone = await h.login(actor.user)
    resp = await actor.client.get(user_url(actor.user.id, "sessions"))
    assert resp.status_code == HTTPStatus.OK
    url = user_url(actor.user.id, "sessions", phone.session_id)
    assert (await actor.client.delete(url)).status_code == HTTPStatus.NO_CONTENT
    assert (await phone.client.get(USERS_URL)).status_code == HTTPStatus.UNAUTHORIZED
    assert (await actor.client.get(USERS_URL)).status_code == HTTPStatus.OK


# ---------------------------------------------------------------- 最后一个超级管理员


@pytest.mark.parametrize(("method", "suffix"), [("POST", "/disable"), ("DELETE", "")])
async def test_last_active_super_admin_survives_concurrent_removal(
    h: IamTestApp, monkeypatch: pytest.MonkeyPatch, method: str, suffix: str
) -> None:
    """A、B 两个超级管理员同时互相停用：A 等到锁时 B 已把 A 停用，A 这边必须 409。"""
    actor = await h.login_as("root", super_admin=True)
    other = await h.login_as("root2", super_admin=True)

    async def concurrent_disable_of_actor() -> None:
        await h.store.update_user(actor.user.id, {"status": UserStatus.DISABLED})

    monkeypatch.setattr(h.store, "lock_super_admins", concurrent_disable_of_actor)
    resp = await actor.client.request(method, user_url(other.user.id) + suffix)
    assert resp.status_code == HTTPStatus.CONFLICT
    assert resp.json()["code"] == "LAST_SUPER_ADMIN"
    stored = await h.store.get_user(other.user.id)
    assert stored is not None
    assert stored.status == UserStatus.ACTIVE
    assert len(await h.sessions.list_user_sessions(other.user.id)) == 1
    assert h.audit.rows == []


async def test_disabled_super_admin_does_not_count(h: IamTestApp) -> None:
    actor = await h.login_as("root", super_admin=True)
    other = await h.create_user("root2", super_admin=True)
    await h.store.update_user(other.id, {"status": UserStatus.DISABLED})
    resp = await actor.client.delete(user_url(other.id))
    assert resp.status_code == HTTPStatus.NO_CONTENT


# ---------------------------------------------------------------- 会话失效与初始密码


@pytest.mark.parametrize("action", ["disable", "reset-password"])
async def test_old_cookie_is_rejected_right_after(h: IamTestApp, action: str) -> None:
    actor = await h.login_as("actor", permissions=USER_ADMIN)
    target = await h.login_as("target", permissions={"iam.user.read"})
    assert (await target.client.get(USERS_URL)).status_code == HTTPStatus.OK
    resp = await actor.client.post(user_url(target.user.id, action))
    assert resp.status_code == HTTPStatus.OK
    assert (await target.client.get(USERS_URL)).status_code == HTTPStatus.UNAUTHORIZED
    # 换个客户端带同一个 token 也不行：服务端会话已删除
    fresh = h.client(token=target.token)
    assert (await fresh.get(USERS_URL)).status_code == HTTPStatus.UNAUTHORIZED


def _row_text(row: object) -> str:
    return repr(sorted((k, repr(v)) for k, v in vars(row).items() if not k.startswith("_")))


async def test_initial_passwords_never_reach_audit_or_logs(
    h: IamTestApp, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    actor = await h.login_as("actor", permissions=USER_ADMIN)
    resp = await actor.client.post(USERS_URL, json={"username": "bob", "display_name": "Bob"})
    created = resp.json()
    user_id, first = created["user"]["id"], created["initial_password"]
    resp = await actor.client.post(user_url(user_id, "reset-password"))
    second = resp.json()["initial_password"]

    rows = h.audit.all_rows()
    assert {row.action for row in rows} >= {"iam.user.create", "iam.user.reset_password"}
    dumped = " ".join(_row_text(row) for row in rows)
    logged = " ".join(record.getMessage() for record in caplog.records)
    for password in (first, second):
        assert password not in dumped
        assert password not in logged
