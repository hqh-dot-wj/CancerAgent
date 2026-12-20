"""角色接口：守卫（未登录 401、无权限 403 并记拒绝审计）、各接口的正常路径、输出结构与成功审计。

越权与业务规则（防提权、超级管理员、不能改自己、账号层级、部门绑定、整体替换的原子性、
即时生效）在 tests/security/test_iam_roles_rules.py。
"""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus
from typing import Any

import pytest
from fastapi.routing import APIRoute

from app.core.config import Settings
from app.iam.api.roles import router
from app.iam.deps import guard_label
from app.iam.permissions import GROUP_BINDABLE_PERMISSIONS, PERMISSIONS, SUPER_ADMIN_ROLE_ID
from app.iam.ports import NewGroup, NewRole, RoleRecord
from tests.helpers.iam_app import TEST_CLIENT_IP, IamTestApp, build_iam_app
from tests.helpers.iam_roles_support import (
    ADMIN_CODES,
    ASSIGN,
    BASE,
    BUILDER_CODES,
    ENDPOINTS,
    MANAGE,
    PERMISSIONS_URL,
    READ,
    ROLES_URL,
    T0,
    Endpoint,
    RecordingStore,
    binding,
    binding_url,
    bindings_url,
    group_of,
    role_url,
    subject_body,
    user_of,
    user_roles_url,
)

pytestmark = pytest.mark.unit

ROLE_OUT_FIELDS = {
    "id",
    "name",
    "description",
    "is_system",
    "permissions",
    "group_bindable",
    "user_count",
    "group_count",
    "created_at",
    "updated_at",
}


async def new_role(h: IamTestApp, name: str, *codes: str) -> RoleRecord:
    return await h.store.create_role(
        NewRole(name=name, description="", permissions=frozenset(codes))
    )


async def direct_roles(h: IamTestApp, user_id: str) -> list[str]:
    return [role.id for role in (await h.store.list_user_roles([user_id]))[user_id]]


# ---------------------------------------------------------------- 守卫


def test_each_route_has_exactly_its_permission_guard() -> None:
    """接口与权限码严格按设计 5.4，守卫直接挂在接口上。"""
    table: dict[tuple[str, str], list[str]] = {}
    for route in router.routes:
        assert isinstance(route, APIRoute)
        calls = [dep.call for dep in route.dependant.dependencies if dep.call is not None]
        labels = [label for label in map(guard_label, calls) if label]
        table.update({(method, route.path): labels for method in route.methods})
    expected = {(e.method, BASE + e.template): [f"permission:{e.permission}"] for e in ENDPOINTS}
    assert table == expected


@pytest.mark.parametrize("endpoint", ENDPOINTS, ids=str)
async def test_anonymous_request_is_401(test_settings: Settings, endpoint: Endpoint) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        resp = await h.client().request(endpoint.method, endpoint.url, json=endpoint.body)
        assert resp.status_code == HTTPStatus.UNAUTHORIZED
        assert resp.json()["code"] == "UNAUTHENTICATED"
        assert h.audit.all_rows() == []


@pytest.mark.parametrize("endpoint", ENDPOINTS, ids=str)
async def test_missing_permission_is_403_and_audited(
    test_settings: Settings, endpoint: Endpoint
) -> None:
    """另外两个角色权限码都有、唯独缺本接口要的那个，也不放行。"""
    async with build_iam_app(router, settings=test_settings) as h:
        others = {READ, MANAGE, ASSIGN} - {endpoint.permission}
        actor = await h.login_as("actor", permissions=others)
        roles_before = await h.store.list_roles()
        resp = await actor.client.request(endpoint.method, endpoint.url, json=endpoint.body)
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == "PERMISSION_DENIED"
        [denied] = h.audit.detached_rows
        assert (denied.action, denied.outcome, denied.error_code, denied.actor_id) == (
            "authz.denied",
            "denied",
            "PERMISSION_DENIED",
            actor.user.id,
        )
        assert denied.summary == {
            "method": endpoint.method,
            "path": BASE + endpoint.template,
            "permission": endpoint.permission,
        }
        assert h.audit.rows == []
        assert await h.store.list_roles() == roles_before


# ---------------------------------------------------------------- 读取


async def test_permission_catalog_keeps_catalog_order(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        reader = await h.login_as("reader", permissions={READ})
        resp = await reader.client.get(PERMISSIONS_URL)
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == [
            {
                "code": p.code,
                "label": p.label,
                "group": p.group,
                "group_bindable": p.code in GROUP_BINDABLE_PERMISSIONS,
            }
            for p in PERMISSIONS
        ]
        assert any(item["group_bindable"] for item in resp.json())
        assert not all(item["group_bindable"] for item in resp.json())


async def test_list_roles_shape_order_and_counts(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        reader = await h.login_as("reader", permissions={READ})
        group = await h.store.create_group(NewGroup(name="研发"))
        await h.store.seed_user("bob", role_ids=["role_builder"])
        await h.store.add_role_binding(binding("role_builder", group_of(group.id)))
        resp = await reader.client.get(ROLES_URL)
        assert resp.status_code == HTTPStatus.OK
        items: list[dict[str, Any]] = resp.json()
        assert all(set(item) == ROLE_OUT_FIELDS for item in items)
        assert items[0]["id"] == SUPER_ADMIN_ROLE_ID
        assert items[-1]["name"] == "测试角色-reader"
        by_id = {item["id"]: item for item in items}
        root = by_id[SUPER_ADMIN_ROLE_ID]
        assert (root["is_system"], root["permissions"], root["user_count"]) == (True, [], 0)
        builder = by_id["role_builder"]
        assert builder["permissions"] == sorted(BUILDER_CODES)
        assert (builder["is_system"], builder["user_count"], builder["group_count"]) == (
            False,
            1,
            1,
        )
        assert by_id["role_admin"]["permissions"] == sorted(ADMIN_CODES)
        # 超级管理员和含「只能授予个人」权限码的角色不能分配给部门
        bindable = {role_id: item["group_bindable"] for role_id, item in by_id.items()}
        assert (bindable[SUPER_ADMIN_ROLE_ID], bindable["role_admin"]) == (False, False)
        assert bindable["role_builder"] is True
        assert builder["created_at"].endswith("Z") and builder["updated_at"].endswith("Z")


async def test_codes_dropped_from_catalog_are_not_shown(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        reader = await h.login_as("reader", permissions={READ})
        legacy = await new_role(h, "旧角色", "model.read", "legacy.removed")
        resp = await reader.client.get(ROLES_URL)
        [item] = [item for item in resp.json() if item["id"] == legacy.id]
        assert item["permissions"] == ["model.read"]


async def test_list_bindings_describes_subjects_and_granter(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        reader = await h.login_as("reader", permissions={READ})
        granter = await h.store.seed_user("granter", display_name="张三")
        alice = await h.store.seed_user("alice", display_name="Alice")
        center = await h.store.create_group(NewGroup(name="研发中心"))
        team = await h.store.create_group(NewGroup(name="平台部", parent_id=center.id))
        await h.store.add_role_bindings(
            [
                binding("role_builder", user_of(alice.id), granted_by=granter.id),
                binding("role_builder", group_of(team.id), at=T0 + timedelta(minutes=1)),
            ]
        )
        # 授权人后来被删除，仍显示原姓名
        await h.store.soft_delete_user(granter.id, T0)
        resp = await reader.client.get(bindings_url("role_builder"))
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == [
            {
                "subject": {
                    "subject_type": "user",
                    "subject_id": alice.id,
                    "name": "Alice",
                    "detail": "alice",
                },
                "granted_by": {"id": granter.id, "username": "granter", "display_name": "张三"},
                "granted_at": "2026-12-20T08:00:00Z",
            },
            {
                "subject": {
                    "subject_type": "group",
                    "subject_id": team.id,
                    "name": "平台部",
                    "detail": "研发中心",
                },
                "granted_by": None,
                "granted_at": "2026-12-20T08:01:00Z",
            },
        ]


async def test_list_bindings_of_unbound_and_missing_roles(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        reader = await h.login_as("reader", permissions={READ})
        assert (await reader.client.get(bindings_url("role_auditor"))).json() == []
        missing = await reader.client.get(bindings_url("role_missing"))
        assert missing.status_code == HTTPStatus.NOT_FOUND
        assert missing.json()["code"] == "ROLE_NOT_FOUND"


# ---------------------------------------------------------------- 新建、修改、删除


async def test_create_role(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions={MANAGE, "model.read", "tool.read"})
        body = {
            "name": "  模型使用者 ",
            "description": "使用模型和工具",
            "permissions": ["tool.read", "model.read", "tool.read"],
        }
        resp = await admin.client.post(ROLES_URL, json=body)
        assert resp.status_code == HTTPStatus.CREATED
        out = resp.json()
        assert set(out) == ROLE_OUT_FIELDS
        assert (out["name"], out["description"]) == ("模型使用者", "使用模型和工具")
        assert out["permissions"] == ["model.read", "tool.read"]
        assert (out["is_system"], out["user_count"], out["group_count"]) == (False, 0, 0)
        stored = await h.store.get_role(out["id"])
        assert stored is not None and stored.permissions == {"model.read", "tool.read"}
        [row] = h.audit.rows
        assert (row.action, row.category, row.outcome) == ("iam.role.create", "iam", "success")
        assert (row.resource_type, row.resource_id, row.resource_name) == (
            "role",
            out["id"],
            "模型使用者",
        )
        assert row.summary == {"permissions": ["model.read", "tool.read"]}
        assert (row.actor_id, row.actor_type, row.actor_name, row.ip) == (
            admin.user.id,
            "user",
            "admin",
            TEST_CLIENT_IP,
        )
        assert h.audit.detached_rows == []


async def test_create_role_with_taken_name_is_409(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions={MANAGE})
        resp = await admin.client.post(ROLES_URL, json={"name": "审计员"})
        assert resp.status_code == HTTPStatus.CONFLICT
        assert resp.json()["code"] == "ROLE_NAME_TAKEN"
        assert h.audit.rows == []


async def test_create_role_with_unknown_code_is_400(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        body = {"name": "飞行员", "permissions": ["model.read", "model.fly"]}
        resp = await root.client.post(ROLES_URL, json=body)
        assert resp.status_code == HTTPStatus.BAD_REQUEST
        assert resp.json()["code"] == "UNKNOWN_PERMISSION"
        assert resp.json()["detail"] == "model.fly"
        assert "飞行员" not in {role.name for role in await h.store.list_roles()}
        assert h.audit.rows == []


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"permissions": []}, id="no-name"),
        pytest.param({"name": "   "}, id="blank-name"),
        pytest.param({"name": "名" * 65}, id="long-name"),
        pytest.param({"name": "运营", "description": "长" * 256}, id="long-description"),
        pytest.param({"name": "运营", "permissions": ["model.read"] * 101}, id="too-many-codes"),
        pytest.param({"name": "运营", "permissions": [""]}, id="blank-code"),
    ],
)
async def test_create_role_validates_body(test_settings: Settings, body: dict[str, Any]) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        resp = await root.client.post(ROLES_URL, json=body)
        assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


async def test_update_role_records_changed_fields(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        codes = {MANAGE, "model.read", "tool.read", "agent.create"}
        admin = await h.login_as("admin", permissions=codes)
        role = await new_role(h, "运营", "model.read", "tool.read")
        body = {
            "name": "运营二",
            "description": "说明",
            "permissions": ["tool.read", "agent.create"],
        }
        resp = await admin.client.patch(role_url(role.id), json=body)
        assert resp.status_code == HTTPStatus.OK
        out = resp.json()
        assert (out["name"], out["description"]) == ("运营二", "说明")
        assert out["permissions"] == ["agent.create", "tool.read"]
        stored = await h.store.get_role(role.id)
        assert stored is not None and stored.permissions == {"agent.create", "tool.read"}
        [row] = h.audit.rows
        assert (row.action, row.resource_type, row.resource_id, row.resource_name) == (
            "iam.role.update",
            "role",
            role.id,
            "运营二",
        )
        assert row.summary == {
            "fields": ["name", "description", "permissions"],
            "name": {"before": "运营", "after": "运营二"},
            "permissions_added": ["agent.create"],
            "permissions_removed": ["model.read"],
        }


async def test_update_role_only_touches_given_fields(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions={MANAGE, "model.read"})
        role = await new_role(h, "运营", "model.read")
        resp = await admin.client.patch(role_url(role.id), json={"description": "新说明"})
        assert resp.status_code == HTTPStatus.OK
        assert (resp.json()["name"], resp.json()["permissions"]) == ("运营", ["model.read"])
        [row] = h.audit.rows
        assert row.summary == {"fields": ["description"]}


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({}, id="empty"),
        pytest.param({"name": "运营", "description": "", "permissions": ["model.read"]}, id="same"),
    ],
)
async def test_update_role_without_changes_writes_nothing(
    test_settings: Settings, body: dict[str, Any]
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions={MANAGE, "model.read"})
        role = await new_role(h, "运营", "model.read")
        resp = await admin.client.patch(role_url(role.id), json=body)
        assert resp.status_code == HTTPStatus.OK
        assert resp.json()["id"] == role.id
        assert await h.store.get_role(role.id) == role
        assert h.audit.rows == []


async def test_update_role_errors(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        role = await new_role(h, "运营", "model.read")
        cases = [
            (role_url("role_missing"), {"name": "随便"}, HTTPStatus.NOT_FOUND, "ROLE_NOT_FOUND"),
            (role_url(role.id), {"name": "审计员"}, HTTPStatus.CONFLICT, "ROLE_NAME_TAKEN"),
            (
                role_url(role.id),
                {"permissions": ["model.fly"]},
                HTTPStatus.BAD_REQUEST,
                "UNKNOWN_PERMISSION",
            ),
        ]
        for url, body, status, code in cases:
            resp = await root.client.patch(url, json=body)
            assert (resp.status_code, resp.json()["code"]) == (status, code)
        assert await h.store.get_role(role.id) == role
        assert h.audit.rows == []


async def test_delete_role_removes_its_bindings(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions={MANAGE, "model.read"})
        role = await new_role(h, "运营", "model.read")
        bob = await h.store.seed_user("bob", role_ids=[role.id])
        group = await h.store.create_group(NewGroup(name="研发"))
        await h.store.add_role_binding(binding(role.id, group_of(group.id)))
        resp = await admin.client.delete(role_url(role.id))
        assert resp.status_code == HTTPStatus.NO_CONTENT
        assert resp.content == b""
        assert await h.store.get_role(role.id) is None
        assert await h.store.list_role_bindings(role.id) == []
        assert await direct_roles(h, bob.id) == []
        [row] = h.audit.rows
        assert (row.action, row.resource_id, row.resource_name) == (
            "iam.role.delete",
            role.id,
            "运营",
        )
        assert row.summary == {"permissions": ["model.read"], "user_count": 1, "group_count": 1}
        again = await admin.client.delete(role_url(role.id))
        assert again.status_code == HTTPStatus.NOT_FOUND
        assert again.json()["code"] == "ROLE_NOT_FOUND"


# ---------------------------------------------------------------- 绑定与撤销


async def test_bind_role_to_user_is_idempotent(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions={ASSIGN, *BUILDER_CODES})
        bob = await h.store.seed_user("bob")
        first = await admin.client.post(
            bindings_url("role_builder"), json=subject_body(user_of(bob.id))
        )
        assert first.status_code == HTTPStatus.NO_CONTENT
        assert first.content == b""
        [stored] = await h.store.list_role_bindings("role_builder")
        assert (stored.subject, stored.granted_by) == (user_of(bob.id), admin.user.id)
        again = await admin.client.post(
            bindings_url("role_builder"), json=subject_body(user_of(bob.id))
        )
        assert again.status_code == HTTPStatus.NO_CONTENT
        [row] = h.audit.rows
        assert (
            row.action,
            row.category,
            row.resource_type,
            row.resource_id,
            row.resource_name,
        ) == (
            "iam.role.bind",
            "iam",
            "role",
            "role_builder",
            "搭建者",
        )
        assert row.summary == {"subject_type": "user", "subject_id": bob.id}


async def test_bind_role_to_group(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions={ASSIGN, *BUILDER_CODES})
        group = await h.store.create_group(NewGroup(name="研发"))
        resp = await admin.client.post(
            bindings_url("role_builder"), json=subject_body(group_of(group.id))
        )
        assert resp.status_code == HTTPStatus.NO_CONTENT
        [stored] = await h.store.list_role_bindings("role_builder")
        assert stored.subject == group_of(group.id)
        [row] = h.audit.rows
        assert row.summary == {"subject_type": "group", "subject_id": group.id}


@pytest.mark.parametrize(
    ("role_id", "subject_type", "subject_id", "code"),
    [
        pytest.param("role_missing", "user", "usr_any", "ROLE_NOT_FOUND", id="role"),
        pytest.param("role_builder", "user", "usr_missing", "USER_NOT_FOUND", id="user"),
        pytest.param("role_builder", "group", "grp_missing", "GROUP_NOT_FOUND", id="group"),
    ],
)
async def test_bind_to_missing_role_or_subject_is_404(
    test_settings: Settings, role_id: str, subject_type: str, subject_id: str, code: str
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        body = {"subject_type": subject_type, "subject_id": subject_id}
        resp = await root.client.post(bindings_url(role_id), json=body)
        assert resp.status_code == HTTPStatus.NOT_FOUND
        assert resp.json()["code"] == code
        assert h.audit.rows == []


async def test_bind_to_deleted_user_or_everyone_is_rejected(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        gone = await h.store.seed_user("gone")
        await h.store.soft_delete_user(gone.id, T0)
        deleted = await root.client.post(
            bindings_url("role_builder"), json=subject_body(user_of(gone.id))
        )
        assert deleted.status_code == HTTPStatus.NOT_FOUND
        everyone = {"subject_type": "everyone", "subject_id": "*"}
        assert (
            await root.client.post(bindings_url("role_builder"), json=everyone)
        ).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        assert (
            await root.client.delete(f"{bindings_url('role_builder')}/everyone/*")
        ).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        assert await h.store.list_role_bindings("role_builder") == []


async def test_unbind_role_from_user_and_group(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions={ASSIGN, *BUILDER_CODES})
        bob = await h.store.seed_user("bob", role_ids=["role_builder"])
        group = await h.store.create_group(NewGroup(name="研发"))
        await h.store.add_role_binding(binding("role_builder", group_of(group.id)))
        for subject in (user_of(bob.id), group_of(group.id)):
            resp = await admin.client.delete(binding_url("role_builder", subject))
            assert resp.status_code == HTTPStatus.NO_CONTENT
        assert await h.store.list_role_bindings("role_builder") == []
        assert [(row.action, row.summary) for row in h.audit.rows] == [
            ("iam.role.unbind", {"subject_type": "user", "subject_id": bob.id}),
            ("iam.role.unbind", {"subject_type": "group", "subject_id": group.id}),
        ]
        # 没有这条绑定：什么都不做，不重复记审计
        again = await admin.client.delete(binding_url("role_builder", user_of(bob.id)))
        assert again.status_code == HTTPStatus.NO_CONTENT
        assert len(h.audit.rows) == 2


async def test_unbind_from_deleted_department_cleans_up(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions={ASSIGN, *BUILDER_CODES})
        await h.store.add_role_binding(binding("role_builder", group_of("grp_gone")))
        resp = await admin.client.delete(binding_url("role_builder", group_of("grp_gone")))
        assert resp.status_code == HTTPStatus.NO_CONTENT
        assert await h.store.list_role_bindings("role_builder") == []


# ---------------------------------------------------------------- 整体替换用户的角色


async def test_set_user_roles_adds_and_removes_in_batch(test_settings: Settings) -> None:
    store = RecordingStore()
    async with build_iam_app(router, settings=test_settings, store=store) as h:
        admin = await h.login_as("admin", permissions={ASSIGN, *ADMIN_CODES})
        bob = await h.store.seed_user("bob", role_ids=["role_builder", "role_auditor"])
        ops = await new_role(h, "运营", "model.read")
        store.binding_writes.clear()
        body = {"role_ids": [ops.id, "role_auditor", ops.id]}
        resp = await admin.client.put(user_roles_url(bob.id), json=body)
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == {
            "roles": [
                {"id": "role_auditor", "name": "审计员", "is_system": False},
                {"id": ops.id, "name": "运营", "is_system": False},
            ]
        }
        assert await direct_roles(h, bob.id) == ["role_auditor", ops.id]
        assert store.binding_writes == ["add_role_bindings", "remove_role_bindings"]
        [added] = await h.store.list_role_bindings(ops.id)
        assert added.granted_by == admin.user.id
        assert [(row.action, row.resource_id, row.resource_name) for row in h.audit.rows] == [
            ("iam.role.bind", ops.id, "运营"),
            ("iam.role.unbind", "role_builder", "搭建者"),
        ]
        expected_summary = {"subject_type": "user", "subject_id": bob.id}
        assert all(row.summary == expected_summary for row in h.audit.rows)


async def test_set_user_roles_to_empty_removes_all(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions={ASSIGN, *ADMIN_CODES})
        bob = await h.store.seed_user("bob", role_ids=["role_builder", "role_auditor"])
        resp = await admin.client.put(user_roles_url(bob.id), json={"role_ids": []})
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == {"roles": []}
        assert await direct_roles(h, bob.id) == []
        assert sorted(row.resource_id or "" for row in h.audit.rows) == [
            "role_auditor",
            "role_builder",
        ]
        assert {row.action for row in h.audit.rows} == {"iam.role.unbind"}


async def test_set_user_roles_without_changes_writes_nothing(test_settings: Settings) -> None:
    store = RecordingStore()
    async with build_iam_app(router, settings=test_settings, store=store) as h:
        admin = await h.login_as("admin", permissions={ASSIGN, *BUILDER_CODES})
        bob = await h.store.seed_user("bob", role_ids=["role_builder"])
        store.binding_writes.clear()
        resp = await admin.client.put(user_roles_url(bob.id), json={"role_ids": ["role_builder"]})
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == {
            "roles": [{"id": "role_builder", "name": "搭建者", "is_system": False}]
        }
        assert store.binding_writes == []
        assert h.audit.rows == []


async def test_set_user_roles_errors_change_nothing(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        bob = await h.store.seed_user("bob", role_ids=["role_builder"])
        missing_role = await root.client.put(
            user_roles_url(bob.id), json={"role_ids": ["role_auditor", "role_missing"]}
        )
        assert missing_role.status_code == HTTPStatus.NOT_FOUND
        assert missing_role.json()["code"] == "ROLE_NOT_FOUND"
        assert missing_role.json()["detail"] == "role_missing"
        missing_user = await root.client.put(user_roles_url("usr_missing"), json={"role_ids": []})
        assert missing_user.status_code == HTTPStatus.NOT_FOUND
        assert missing_user.json()["code"] == "USER_NOT_FOUND"
        for body in ({}, {"role_ids": ["role_builder"] * 101}, {"role_ids": [""]}):
            resp = await root.client.put(user_roles_url(bob.id), json=body)
            assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        assert await direct_roles(h, bob.id) == ["role_builder"]
        assert h.audit.rows == []
