"""资源授权接口的越权测试：谁能看授权、能授到哪一级、能改删哪些行、能不能转移。

路由用 tests/helpers/iam_app.py 装配（真实会话 Cookie、CSRF、资源守卫），资源由假解析器提供。
"""

from __future__ import annotations

from http import HTTPStatus

import pytest

from app.core.config import Settings
from app.iam.api.grants import router
from app.iam.permissions import EVERYONE, Level, Subject, resource_actions
from app.iam.ports import NewGroup, UserStatus
from tests.helpers.iam_app import IamTestApp, LoggedIn, build_iam_app
from tests.helpers.iam_grants_api import (
    KB,
    KB_ID,
    TOOL,
    TOOL_ID,
    add_kb,
    add_tool,
    audit_rows,
    denial_rows,
    grant_body,
    grant_row_url,
    grants_url,
    group_subject,
    problem,
    resource_columns,
    seed_grant,
    status_and_code,
    stored_level,
    transfer_url,
    user_subject,
)

pytestmark = pytest.mark.security

NOT_FOUND = (HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", "资源不存在")


async def login_with_grant(h: IamTestApp, username: str, level: Level) -> LoggedIn:
    logged = await h.login_as(username)
    await seed_grant(h, user_subject(logged.user.id), level)
    return logged


def every_endpoint(rid: str, target: Subject) -> list[tuple[str, str, dict[str, object] | None]]:
    return [
        ("GET", grants_url(rid), None),
        ("PUT", grants_url(rid), grant_body(target, Level.VIEW)),
        ("DELETE", grant_row_url(target, rid), None),
        ("POST", transfer_url(rid), {"new_owner_id": target.id}),
    ]


# ---------------------------------------------------------------- 看不到、看得到但不能管


async def test_stranger_gets_the_same_404_as_a_missing_resource(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        peer = await h.create_user("peer")
        add_kb(h, owner.id)
        await seed_grant(h, user_subject(peer.id), Level.EDIT)
        stranger = await h.login_as("stranger")
        target = user_subject(peer.id)
        hidden = every_endpoint(KB_ID, target)
        missing = every_endpoint("kb_missing", target)
        for (method, url, body), (_, missing_url, _) in zip(hidden, missing, strict=True):
            resp = await stranger.client.request(method, url, json=body)
            absent = await stranger.client.request(method, missing_url, json=body)
            assert problem(resp) == problem(absent) == NOT_FOUND, method
        assert await stored_level(h, target) == Level.EDIT
        assert h.resolver(KB).refs[KB_ID].owner_id == owner.id
        assert h.audit.all_rows() == []


async def test_viewer_is_forbidden_everywhere(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        add_kb(h, owner.id)
        viewer = await login_with_grant(h, "viewer", Level.VIEW)
        resp = await viewer.client.get(grants_url())
        assert problem(resp) == (HTTPStatus.FORBIDDEN, "PERMISSION_DENIED", "没有权限执行此操作")
        (row,) = denial_rows(h)
        assert resource_columns(row) == ("knowledge_base", KB_ID, "手册")
        assert row.summary["action"] == "grant"
        for method, url, body in every_endpoint(KB_ID, user_subject(owner.id)):
            resp = await viewer.client.request(method, url, json=body)
            assert resp.status_code == HTTPStatus.FORBIDDEN, method


async def test_unauthenticated_and_csrf_are_rejected_first(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.login_as("owner")
        add_kb(h, owner.user.id)
        assert (await h.client().get(grants_url())).status_code == HTTPStatus.UNAUTHORIZED
        bare = h.client(csrf_header=False, token=owner.token)
        resp = await bare.put(grants_url(), json=grant_body(EVERYONE, Level.VIEW))
        assert resp.json()["code"] == "CSRF_REJECTED"


# ---------------------------------------------------------------- 「管理」级被授权人


async def test_manager_grants_only_below_manage(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        peer = await h.create_user("peer")
        add_kb(h, owner.id)
        manager = await login_with_grant(h, "manager", Level.MANAGE)
        listing = (await manager.client.get(grants_url())).json()
        assert listing["grantable_levels"] == [1, 2, 3]
        assert listing["my_actions"] == ["edit", "grant", "use", "view"]
        ok = await manager.client.put(grants_url(), json=grant_body(user_subject(peer.id), 3))
        assert ok.status_code == HTTPStatus.OK
        resp = await manager.client.put(grants_url(), json=grant_body(user_subject(peer.id), 4))
        assert problem(resp) == (HTTPStatus.FORBIDDEN, "LEVEL_NOT_GRANTABLE", "不能授予这个级别")
        assert await stored_level(h, user_subject(peer.id)) == Level.EDIT
        (row,) = denial_rows(h)
        assert row.error_code == "LEVEL_NOT_GRANTABLE"
        assert resource_columns(row) == ("knowledge_base", KB_ID, "手册")
        assert row.summary["level"] == Level.MANAGE
        assert row.summary["subject_id"] == peer.id


async def test_manager_cannot_change_or_remove_another_manager(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        boss = await h.create_user("boss")
        add_kb(h, owner.id)
        await seed_grant(h, user_subject(boss.id), Level.MANAGE)
        manager = await login_with_grant(h, "manager", Level.MANAGE)
        boss_row = user_subject(boss.id)
        lowered = await manager.client.put(grants_url(), json=grant_body(boss_row, 1))
        assert problem(lowered) == (HTTPStatus.FORBIDDEN, "PERMISSION_DENIED", "不能修改这条授权")
        removed = await manager.client.delete(grant_row_url(boss_row))
        assert problem(removed) == (HTTPStatus.FORBIDDEN, "PERMISSION_DENIED", "不能删除这条授权")
        assert await stored_level(h, boss_row) == Level.MANAGE
        set_denial, remove_denial = denial_rows(h)
        assert set_denial.summary["previous_level"] == Level.MANAGE
        assert remove_denial.summary["level"] == Level.MANAGE
        assert {set_denial.resource_id, remove_denial.resource_id} == {KB_ID}

        own_row = user_subject(manager.user.id)
        resp = await manager.client.delete(grant_row_url(own_row))
        assert resp.status_code == HTTPStatus.NO_CONTENT
        assert await stored_level(h, own_row) is None
        (row,) = audit_rows(h, "iam.grant.remove")
        assert row.summary == {
            "subject_type": "user",
            "subject_id": manager.user.id,
            "self": True,
            "level": Level.MANAGE,
        }


async def test_manager_via_department_cannot_touch_the_department_row(
    test_settings: Settings,
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        add_kb(h, owner.id)
        dept = await h.store.create_group(NewGroup(name="研发"))
        manager = await h.login_as("manager", group_ids=[dept.id])
        dept_row = group_subject(dept.id)
        await seed_grant(h, dept_row, Level.MANAGE)
        assert (await manager.client.get(grants_url())).status_code == HTTPStatus.OK
        resp = await manager.client.delete(grant_row_url(dept_row))
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert await stored_level(h, dept_row) == Level.MANAGE


async def test_manager_cannot_transfer(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        heir = await h.create_user("heir")
        add_kb(h, owner.id)
        manager = await login_with_grant(h, "manager", Level.MANAGE)
        resp = await manager.client.post(transfer_url(), json={"new_owner_id": heir.id})
        assert problem(resp) == (HTTPStatus.FORBIDDEN, "PERMISSION_DENIED", "没有权限执行此操作")
        assert h.resolver(KB).refs[KB_ID].owner_id == owner.id
        (row,) = denial_rows(h)
        assert row.summary["action"] == "transfer"


# ---------------------------------------------------------------- 所有者


async def test_owner_grants_manage_and_transfers(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.login_as("owner")
        heir = await h.create_user("heir")
        helper = await h.create_user("helper")
        add_kb(h, owner.user.id)
        await seed_grant(h, user_subject(heir.id), Level.EDIT)
        resp = await owner.client.put(grants_url(), json=grant_body(user_subject(helper.id), 4))
        assert resp.status_code == HTTPStatus.OK
        assert resp.json()["level"] == Level.MANAGE

        resp = await owner.client.post(transfer_url(), json={"new_owner_id": heir.id})
        assert resp.status_code == HTTPStatus.NO_CONTENT
        assert resp.content == b""
        assert h.resolver(KB).refs[KB_ID].owner_id == heir.id
        former = await h.store.get_resource_grant(KB, KB_ID, user_subject(owner.user.id))
        assert former is not None
        assert (former.level, former.granted_by) == (Level.MANAGE, owner.user.id)
        assert await stored_level(h, user_subject(heir.id)) is None
        assert await stored_level(h, user_subject(helper.id)) == Level.MANAGE
        (row,) = audit_rows(h, "iam.resource.transfer")
        assert row.summary == {"old_owner_id": owner.user.id, "new_owner_id": heir.id}
        assert row.category == "iam"
        assert resource_columns(row) == ("knowledge_base", KB_ID, "手册")

        # 原所有者现在只是「管理」级：还能授权，不能再转移
        listing = (await owner.client.get(grants_url())).json()
        assert listing["owner"]["id"] == heir.id
        assert listing["grantable_levels"] == [1, 2, 3]
        again = await owner.client.post(transfer_url(), json={"new_owner_id": helper.id})
        assert again.status_code == HTTPStatus.FORBIDDEN


async def test_grant_targets_must_be_valid(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.login_as("owner")
        add_kb(h, owner.user.id)
        disabled = await h.store.seed_user("disabled", status=UserStatus.DISABLED)
        deleted = await h.create_user("deleted")
        await h.store.soft_delete_user(deleted.id, deleted.created_at)
        cases = [
            (user_subject(owner.user.id), HTTPStatus.BAD_REQUEST, "GRANT_TO_OWNER"),
            (user_subject(disabled.id), HTTPStatus.NOT_FOUND, "SUBJECT_NOT_FOUND"),
            (user_subject(deleted.id), HTTPStatus.NOT_FOUND, "SUBJECT_NOT_FOUND"),
            (user_subject("usr_missing"), HTTPStatus.NOT_FOUND, "SUBJECT_NOT_FOUND"),
            (group_subject("grp_missing"), HTTPStatus.NOT_FOUND, "SUBJECT_NOT_FOUND"),
        ]
        for subject, status, code in cases:
            resp = await owner.client.put(grants_url(), json=grant_body(subject, 1))
            assert status_and_code(resp) == (status, code), subject
        assert await h.store.list_resource_grants(KB, KB_ID) == []
        assert h.audit.all_rows() == []


# ---------------------------------------------------------------- 能管不能看（manage_any）


async def test_manage_any_manages_without_viewing(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        peer = await h.create_user("peer")
        add_kb(h, owner.id)
        await seed_grant(h, user_subject(peer.id), Level.MANAGE)
        admin = await h.login_as("admin", permissions={"knowledge.manage_any"})
        listing = (await admin.client.get(grants_url())).json()
        assert listing["my_actions"] == ["delete", "grant", "transfer"]
        assert listing["grantable_levels"] == [1, 2, 3, 4]
        assert [item["editable"] for item in listing["items"]] == [True]

        own_row = user_subject(admin.user.id)
        resp = await admin.client.put(grants_url(), json=grant_body(own_row, 1))
        assert resp.status_code == HTTPStatus.OK
        (row,) = audit_rows(h, "iam.grant.set")
        assert row.summary == {
            "subject_type": "user",
            "subject_id": admin.user.id,
            "self": True,
            "level": Level.VIEW,
            "previous_level": None,
        }
        assert row.actor_id == admin.user.id

        removed = await admin.client.delete(grant_row_url(user_subject(peer.id)))
        assert removed.status_code == HTTPStatus.NO_CONTENT
        moved = await admin.client.post(transfer_url(), json={"new_owner_id": peer.id})
        assert moved.status_code == HTTPStatus.NO_CONTENT
        assert h.resolver(KB).refs[KB_ID].owner_id == peer.id
        assert await stored_level(h, user_subject(owner.id)) == Level.MANAGE


async def test_super_admin_has_every_action(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        add_kb(h, owner.id)
        root = await h.login_as("root", super_admin=True)
        listing = (await root.client.get(grants_url())).json()
        assert listing["my_actions"] == sorted(resource_actions(KB))
        assert listing["can_grant_everyone"] is True
        resp = await root.client.put(grants_url(), json=grant_body(EVERYONE, 2))
        assert resp.status_code == HTTPStatus.OK


# ---------------------------------------------------------------- 全员


async def test_everyone_requires_the_permission(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        plain = await h.login_as("plain")
        add_kb(h, plain.user.id)
        assert (await plain.client.get(grants_url())).json()["can_grant_everyone"] is False
        resp = await plain.client.put(grants_url(), json=grant_body(EVERYONE, 1))
        assert problem(resp) == (HTTPStatus.FORBIDDEN, "PERMISSION_DENIED", "没有权限授权给全员")
        (row,) = denial_rows(h)
        assert row.summary["permission"] == "iam.grant.everyone"
        assert row.resource_id == KB_ID
        assert await stored_level(h, EVERYONE) is None


async def test_everyone_subject_id_must_be_star(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.login_as("owner", permissions={"iam.grant.everyone"})
        add_kb(h, owner.user.id)
        assert (await owner.client.get(grants_url())).json()["can_grant_everyone"] is True
        bogus = {"subject_type": "everyone", "subject_id": "all", "level": 1}
        resp = await owner.client.put(grants_url(), json=bogus)
        assert status_and_code(resp) == (HTTPStatus.NOT_FOUND, "SUBJECT_NOT_FOUND")
        resp = await owner.client.put(grants_url(), json=grant_body(EVERYONE, 1))
        assert resp.status_code == HTTPStatus.OK
        assert resp.json()["subject"] == {
            "subject_type": "everyone",
            "subject_id": "*",
            "name": "全员",
            "detail": None,
        }


# ---------------------------------------------------------------- 工具：无所有者、只开放「使用」


async def test_tool_grants_use_only_and_has_no_transfer(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        add_tool(h)
        peer = await h.create_user("peer")
        tool_admin = await h.login_as("tool_admin", permissions={"tool.manage"})
        url = grants_url(TOOL_ID, TOOL)
        listing = (await tool_admin.client.get(url)).json()
        assert listing["owner"] is None
        assert listing["grantable_levels"] == [Level.USE]
        assert listing["my_actions"] == ["grant", "use"]
        resp = await tool_admin.client.put(url, json=grant_body(user_subject(peer.id), 3))
        assert status_and_code(resp) == (HTTPStatus.FORBIDDEN, "LEVEL_NOT_GRANTABLE")
        resp = await tool_admin.client.put(url, json=grant_body(user_subject(peer.id), 2))
        assert resp.status_code == HTTPStatus.OK
        moved = await tool_admin.client.post(
            transfer_url(TOOL_ID, TOOL), json={"new_owner_id": peer.id}
        )
        assert moved.status_code == HTTPStatus.FORBIDDEN

        user = await h.login(peer)
        assert (await user.client.get(url)).status_code == HTTPStatus.FORBIDDEN
        stranger = await h.login_as("stranger")
        assert problem(await stranger.client.get(url)) == NOT_FOUND


# ---------------------------------------------------------------- 资源类型、资源 id 不存在


@pytest.mark.parametrize(
    ("method", "url"),
    [
        pytest.param("GET", grants_url(KB_ID, "folder"), id="unknown-type"),
        pytest.param("GET", grants_url(KB_ID, "agent"), id="type-not-registered"),
        pytest.param("GET", grants_url("kb_missing"), id="missing-id"),
        pytest.param("PUT", grants_url(KB_ID, "folder"), id="put-unknown-type"),
        pytest.param("DELETE", grant_row_url(EVERYONE, "kb_missing"), id="delete-missing-id"),
        pytest.param("POST", transfer_url(KB_ID, "folder"), id="transfer-unknown-type"),
    ],
)
async def test_unknown_type_or_id_is_404(test_settings: Settings, method: str, url: str) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        owner = await h.create_user("owner")
        add_kb(h, owner.id)
        root = await h.login_as("root", super_admin=True)
        bodies = {"PUT": grant_body(EVERYONE, Level.VIEW), "POST": {"new_owner_id": owner.id}}
        resp = await root.client.request(method, url, json=bodies.get(method))
        assert problem(resp) == NOT_FOUND
