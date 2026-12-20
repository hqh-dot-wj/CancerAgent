"""资源授权接口的行为测试：列表内容与排序、每行能否改删、写入与审计、请求校验、OpenAPI。

越权场景（谁能看、能授到哪一级、能否转移）见 tests/security/test_iam_grants_authz.py。
"""

from __future__ import annotations

from datetime import datetime
from http import HTTPStatus
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from app.core.config import Settings
from app.iam.api.grants import router
from app.iam.deps import guard_label
from app.iam.permissions import EVERYONE, Level, resource_actions
from app.iam.ports import NewGroup, UserRecord, UserStatus
from tests.helpers.iam_app import IamTestApp, build_iam_app
from tests.helpers.iam_grants_api import (
    KB,
    KB_ID,
    add_kb,
    audit_rows,
    grant_body,
    grant_row_url,
    grants_url,
    group_subject,
    resource_columns,
    seed_grant,
    status_and_code,
    stored_level,
    transfer_url,
    user_subject,
)

pytestmark = pytest.mark.unit

T, F = True, False


def brief(user: UserRecord) -> dict[str, str]:
    return {"id": user.id, "username": user.username, "display_name": user.display_name}


def described(items: list[dict[str, Any]]) -> list[tuple[str, str, str | None]]:
    return [
        (item["subject"]["subject_type"], item["subject"]["name"], item["subject"]["detail"])
        for item in items
    ]


# ---------------------------------------------------------------- 列表


async def test_list_describes_subjects_and_sorts_them(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.login_as("owner", permissions={"iam.grant.everyone"})
        add_kb(h, owner.user.id)
        center = await h.store.create_group(NewGroup(name="研发中心"))
        platform = await h.store.create_group(NewGroup(name="平台部", parent_id=center.id))
        market = await h.store.create_group(NewGroup(name="市场部"))
        alice = await h.create_user("alice", display_name="Alice")
        bob = await h.create_user("bob", display_name="Bob")
        ghost = await h.create_user("ghost", display_name="Ghost")
        granter = await h.create_user("granter", display_name="授权人")
        # 存储按授权时间返回；这里故意让时间顺序与应有的显示顺序相反
        await seed_grant(h, user_subject(ghost.id), Level.VIEW, minutes=0)
        await seed_grant(h, user_subject(bob.id), Level.EDIT, granted_by=granter.id, minutes=1)
        await seed_grant(h, user_subject(alice.id), Level.VIEW, minutes=2)
        await seed_grant(h, group_subject(platform.id), Level.EDIT, minutes=3)
        await seed_grant(h, group_subject(market.id), Level.USE, minutes=4)
        await seed_grant(h, EVERYONE, Level.VIEW, granted_by=owner.user.id, minutes=5)
        await h.store.soft_delete_user(ghost.id, ghost.created_at)
        await h.store.soft_delete_user(granter.id, granter.created_at)

        resp = await owner.client.get(grants_url())
        assert resp.status_code == HTTPStatus.OK
        body = resp.json()
        assert body["resource"] == {
            "resource_type": "knowledge_base",
            "resource_id": KB_ID,
            "name": "手册",
        }
        assert body["owner"] == brief(owner.user)
        assert body["my_actions"] == sorted(resource_actions(KB))
        assert body["grantable_levels"] == [1, 2, 3, 4]
        assert body["can_grant_everyone"] is True
        items = body["items"]
        assert described(items) == [
            ("everyone", "全员", None),
            ("group", "市场部", None),
            ("group", "平台部", "研发中心"),
            ("user", "Alice", "alice"),
            ("user", "Bob", "bob"),
            ("user", "Ghost", "ghost"),  # 已删除的用户仍显示原名
        ]
        assert [item["level"] for item in items] == [1, 2, 3, 1, 3, 1]
        everyone, _, _, alice_row, bob_row, _ = items
        assert everyone["granted_by"] == brief(owner.user)
        assert bob_row["granted_by"] == brief(granter)  # 已删除的授权人也显示原名
        assert alice_row["granted_by"] is None
        assert bob_row["granted_at"] == "2026-12-01T08:01:00Z"


async def test_empty_list_still_reports_owner_and_abilities(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner", display_name="王")
        add_kb(h, owner.id)
        admin = await h.login_as("admin", permissions={"knowledge.manage_any"})
        body = (await admin.client.get(grants_url())).json()
        assert body["items"] == []
        assert body["owner"] == brief(owner)
        assert body["can_grant_everyone"] is False


ALL_FLAGS = {name: (T, T) for name in ("boss", "manager", "editor", "全员", "研发")}


@pytest.mark.parametrize(
    ("actor", "expected"),
    [
        pytest.param("owner", ALL_FLAGS | {"全员": (F, T)}, id="owner-without-everyone"),
        pytest.param("owner+everyone", ALL_FLAGS, id="owner-with-everyone"),
        pytest.param(
            "manager",
            {"boss": (F, F), "manager": (T, T), "editor": (T, T), "全员": (F, T), "研发": (F, F)},
            id="manager",
        ),
        pytest.param("manage_any", ALL_FLAGS | {"全员": (F, T)}, id="manage-any"),
        pytest.param("super", ALL_FLAGS, id="super-admin"),
    ],
)
async def test_row_flags_follow_the_actor(
    test_settings: Settings, actor: str, expected: dict[str, tuple[bool, bool]]
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        codes = {"iam.grant.everyone"} if actor == "owner+everyone" else set()
        owner = await h.create_user("owner", permissions=codes)
        add_kb(h, owner.id)
        dept = await h.store.create_group(NewGroup(name="研发"))
        boss = await h.create_user("boss")
        manager = await h.create_user("manager")
        editor = await h.create_user("editor")
        await seed_grant(h, user_subject(boss.id), Level.MANAGE)
        await seed_grant(h, user_subject(manager.id), Level.MANAGE)
        await seed_grant(h, user_subject(editor.id), Level.EDIT)
        await seed_grant(h, EVERYONE, Level.VIEW)
        await seed_grant(h, group_subject(dept.id), Level.MANAGE)
        logged = await h.login(await _actor(h, actor, owner=owner, manager=manager))
        items = (await logged.client.get(grants_url())).json()["items"]
        flags = {item["subject"]["name"]: (item["editable"], item["removable"]) for item in items}
        assert flags == expected


async def _actor(
    h: IamTestApp, actor: str, *, owner: UserRecord, manager: UserRecord
) -> UserRecord:
    if actor == "manage_any":
        return await h.create_user("admin", permissions={"knowledge.manage_any"})
    if actor == "super":
        return await h.create_user("root", super_admin=True)
    return manager if actor == "manager" else owner


async def test_stray_row_of_the_owner_is_removable_but_not_editable(
    test_settings: Settings,
) -> None:
    """所有者不落授权表；万一有这样一行，改它会被 GRANT_TO_OWNER 拒绝，只能删。"""
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        add_kb(h, owner.id)
        await seed_grant(h, user_subject(owner.id), Level.VIEW)
        root = await h.login_as("root", super_admin=True)
        (item,) = (await root.client.get(grants_url())).json()["items"]
        assert (item["editable"], item["removable"]) == (False, True)


# ---------------------------------------------------------------- 设置授权


async def test_set_grant_creates_then_overwrites(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.login_as("owner")
        bob = await h.create_user("bob", display_name="Bob")
        add_kb(h, owner.user.id)
        resp = await owner.client.put(grants_url(), json=grant_body(user_subject(bob.id), 3))
        assert resp.status_code == HTTPStatus.OK
        body = resp.json()
        granted_at = datetime.fromisoformat(body.pop("granted_at"))
        assert granted_at.utcoffset() is not None
        assert body == {
            "subject": {
                "subject_type": "user",
                "subject_id": bob.id,
                "name": "Bob",
                "detail": "bob",
            },
            "level": 3,
            "granted_by": brief(owner.user),
            "editable": True,
            "removable": True,
        }
        (created,) = audit_rows(h, "iam.grant.set")
        assert (created.category, created.outcome) == ("iam", "success")
        assert resource_columns(created) == ("knowledge_base", KB_ID, "手册")
        assert (created.actor_id, created.actor_name) == (owner.user.id, "owner")
        assert created.summary == {
            "subject_type": "user",
            "subject_id": bob.id,
            "level": 3,
            "previous_level": None,
        }

        resp = await owner.client.put(grants_url(), json=grant_body(user_subject(bob.id), 1))
        assert resp.json()["level"] == Level.VIEW
        _, changed = audit_rows(h, "iam.grant.set")
        assert (changed.summary["level"], changed.summary["previous_level"]) == (1, 3)
        (row,) = await h.store.list_resource_grants(KB, KB_ID)
        assert (row.subject, row.level, row.granted_by) == (
            user_subject(bob.id),
            Level.VIEW,
            owner.user.id,
        )


async def test_set_grant_to_a_department_shows_its_path(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.login_as("owner")
        add_kb(h, owner.user.id)
        center = await h.store.create_group(NewGroup(name="研发中心"))
        team = await h.store.create_group(NewGroup(name="平台部", parent_id=center.id))
        resp = await owner.client.put(grants_url(), json=grant_body(group_subject(team.id), 2))
        assert resp.json()["subject"] == {
            "subject_type": "group",
            "subject_id": team.id,
            "name": "平台部",
            "detail": "研发中心",
        }
        assert await stored_level(h, group_subject(team.id)) == Level.USE


async def test_self_downgrade_returns_flags_after_the_change(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        add_kb(h, owner.id)
        manager = await h.login_as("manager")
        own_row = user_subject(manager.user.id)
        await seed_grant(h, own_row, Level.MANAGE)
        resp = await manager.client.put(grants_url(), json=grant_body(own_row, 3))
        assert resp.status_code == HTTPStatus.OK
        # 降到「编辑」后他已没有授权动作，这一行对他不再可改、可删
        assert (resp.json()["editable"], resp.json()["removable"]) == (False, False)
        (row,) = audit_rows(h, "iam.grant.set")
        assert row.summary["self"] is True
        assert row.summary["previous_level"] == Level.MANAGE
        assert (await manager.client.get(grants_url())).status_code == HTTPStatus.FORBIDDEN


async def test_owner_level_is_never_grantable(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        peer = await h.create_user("peer")
        add_kb(h, root.user.id)
        resp = await root.client.put(grants_url(), json=grant_body(user_subject(peer.id), 5))
        assert status_and_code(resp) == (HTTPStatus.FORBIDDEN, "LEVEL_NOT_GRANTABLE")
        assert await stored_level(h, user_subject(peer.id)) is None


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"subject_type": "user", "subject_id": "usr_x", "level": 0}, id="level-0"),
        pytest.param({"subject_type": "user", "subject_id": "usr_x", "level": 6}, id="level-6"),
        pytest.param({"subject_type": "role", "subject_id": "r", "level": 1}, id="bad-type"),
        pytest.param({"subject_type": "user", "subject_id": "  ", "level": 1}, id="blank-id"),
        pytest.param({"subject_type": "user", "subject_id": "u" * 65, "level": 1}, id="long-id"),
        pytest.param({"subject_type": "user", "subject_id": "usr_x"}, id="no-level"),
    ],
)
async def test_invalid_grant_bodies_are_422(test_settings: Settings, body: dict[str, Any]) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.login_as("owner")
        add_kb(h, owner.user.id)
        resp = await owner.client.put(grants_url(), json=body)
        assert status_and_code(resp) == (HTTPStatus.UNPROCESSABLE_ENTITY, "VALIDATION_ERROR")
        assert h.audit.all_rows() == []


# ---------------------------------------------------------------- 删除授权


async def test_remove_grant(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.login_as("owner")
        bob = await h.create_user("bob")
        gone = await h.create_user("gone")
        add_kb(h, owner.user.id)
        await seed_grant(h, user_subject(bob.id), Level.EDIT)
        await seed_grant(h, EVERYONE, Level.VIEW)
        await seed_grant(h, user_subject(gone.id), Level.USE)
        await h.store.soft_delete_user(gone.id, gone.created_at)

        resp = await owner.client.delete(grant_row_url(user_subject(bob.id)))
        assert (resp.status_code, resp.content) == (HTTPStatus.NO_CONTENT, b"")
        (row,) = audit_rows(h, "iam.grant.remove")
        assert row.summary == {"subject_type": "user", "subject_id": bob.id, "level": 3}
        assert resource_columns(row) == ("knowledge_base", KB_ID, "手册")
        again = await owner.client.delete(grant_row_url(user_subject(bob.id)))
        assert status_and_code(again) == (HTTPStatus.NOT_FOUND, "GRANT_NOT_FOUND")
        # 全员行的 id 是 '*'；已删除用户残留的行也能清掉
        assert (await owner.client.delete(grant_row_url(EVERYONE))).status_code == 204
        assert (await owner.client.delete(grant_row_url(user_subject(gone.id)))).status_code == 204
        assert await h.store.list_resource_grants(KB, KB_ID) == []
        bad = await owner.client.delete(f"{grants_url()}/role/r_1")
        assert bad.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


# ---------------------------------------------------------------- 转移所有者


async def test_transfer_rejects_invalid_targets(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.login_as("owner")
        add_kb(h, owner.user.id)
        disabled = await h.store.seed_user("disabled", status=UserStatus.DISABLED)
        deleted = await h.create_user("deleted")
        await h.store.soft_delete_user(deleted.id, deleted.created_at)
        for target in (owner.user.id, disabled.id, deleted.id, "usr_missing"):
            resp = await owner.client.post(transfer_url(), json={"new_owner_id": target})
            assert status_and_code(resp) == (HTTPStatus.BAD_REQUEST, "INVALID_TRANSFER_TARGET")
        blank = await owner.client.post(transfer_url(), json={"new_owner_id": ""})
        assert blank.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        assert h.resolver(KB).refs[KB_ID].owner_id == owner.user.id
        assert await h.store.list_resource_grants(KB, KB_ID) == []
        assert h.audit.rows == []
        # 失败审计走独立事务；同一人对同一资源的同一拒绝一分钟一条，这里只留第一次
        [failed] = h.audit.detached_rows
        assert (failed.action, failed.outcome, failed.error_code) == (
            "iam.resource.transfer",
            "failure",
            "INVALID_TRANSFER_TARGET",
        )
        assert (failed.resource_type, failed.resource_id, failed.actor_id) == (
            KB.value,
            KB_ID,
            owner.user.id,
        )
        assert failed.summary == {"old_owner_id": owner.user.id, "new_owner_id": owner.user.id}


async def test_transfer_by_admin_records_admin_as_granter(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        heir = await h.create_user("heir")
        add_kb(h, owner.id)
        await seed_grant(h, user_subject(heir.id), Level.VIEW)
        admin = await h.login_as("admin", permissions={"knowledge.manage_any"})
        resp = await admin.client.post(transfer_url(), json={"new_owner_id": heir.id})
        assert resp.status_code == HTTPStatus.NO_CONTENT
        former = await h.store.get_resource_grant(KB, KB_ID, user_subject(owner.id))
        assert former is not None
        assert (former.level, former.granted_by) == (Level.MANAGE, admin.user.id)
        assert await stored_level(h, user_subject(heir.id)) is None
        (row,) = audit_rows(h, "iam.resource.transfer")
        assert row.actor_id == admin.user.id
        assert row.summary == {"old_owner_id": owner.id, "new_owner_id": heir.id}


# ---------------------------------------------------------------- 路由定义


def test_openapi_lists_path_params_and_no_query_params() -> None:
    app = FastAPI()
    app.include_router(router)
    paths = app.openapi()["paths"]
    base = "/api/admin/v1/iam/resources/{resource_type}/{resource_id}"
    expected = {
        (f"{base}/grants", "get"): {"resource_type", "resource_id"},
        (f"{base}/grants", "put"): {"resource_type", "resource_id"},
        (f"{base}/grants/{{subject_type}}/{{subject_id}}", "delete"): {
            "resource_type",
            "resource_id",
            "subject_type",
            "subject_id",
        },
        (f"{base}/transfer", "post"): {"resource_type", "resource_id"},
    }
    for (path, method), names in expected.items():
        operation = paths[path][method]
        params = operation.get("parameters", [])
        assert {p["name"] for p in params if p["in"] == "path"} == names
        assert [p for p in params if p["in"] != "path"] == []
        assert operation["tags"] == ["admin-iam-grants"]


def test_every_route_is_behind_a_resource_guard() -> None:
    labels: dict[tuple[str, ...], set[str]] = {}
    for route in router.routes:
        assert isinstance(route, APIRoute)
        found = {guard_label(dep.call) for dep in route.dependant.dependencies if dep.call}
        labels[tuple(sorted(route.methods))] = {label for label in found if label}
    assert labels == {
        ("GET",): {"resource:*:grant"},
        ("PUT",): {"resource:*:grant"},
        ("DELETE",): {"resource:*:grant"},
        ("POST",): {"resource:*:transfer"},
    }
