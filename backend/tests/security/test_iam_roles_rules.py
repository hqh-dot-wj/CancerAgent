"""角色规则的越权测试（设计 2.5、2.6）。

- 防提权：新建、修改（改前 ∪ 改后）、删除角色，分配、撤销角色，涉及的权限码都不能超出自己；
- 超级管理员角色：只有超级管理员能授予、撤销，只能绑给个人，不能撤掉最后一个；系统角色不能改删；
- 不能改自己的角色，不能改权限比自己高的人的角色（含经部门继承来的权限）；
- 部门绑定：只能绑可授予部门的角色，已绑部门的角色不能加入只能授予个人的权限；
- 整体替换：任何一个角色违规，整个请求什么都不改；
- 角色变化对下一个请求立即生效。

业务规则产生的 403 都要记一条拒绝审计，并带上资源列（角色或用户）。
"""

from __future__ import annotations

from http import HTTPStatus

import pytest
from fastapi import APIRouter, Depends

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.iam.api.roles import router
from app.iam.deps import require_permission
from app.iam.permissions import PERMISSION_CODES, SUPER_ADMIN_ROLE_ID
from app.iam.ports import NewGroup, NewRole, RoleRecord, UserStatus
from tests.helpers.iam_app import IamTestApp, build_iam_app
from tests.helpers.iam_roles_support import (
    ASSIGN,
    BUILDER_CODES,
    MANAGE,
    ROLES_URL,
    ConcurrentRevokeStore,
    RecordingStore,
    binding,
    binding_url,
    bindings_url,
    denials,
    group_of,
    role_url,
    subject_body,
    user_of,
    user_roles_url,
)

pytestmark = pytest.mark.security

AUDIT_PROBE_URL = "/api/test/audit-logs"
MODEL_PROBE_URL = "/api/test/models"

probe = APIRouter(prefix="/api/test")


@probe.get("/audit-logs", dependencies=[Depends(require_permission("audit.log.read"))])
async def audit_probe() -> dict[str, bool]:
    return {"ok": True}


@probe.get("/models", dependencies=[Depends(require_permission("model.read"))])
async def model_probe() -> dict[str, bool]:
    return {"ok": True}


async def new_role(h: IamTestApp, name: str, *codes: str) -> RoleRecord:
    return await h.store.create_role(
        NewRole(name=name, description="", permissions=frozenset(codes))
    )


async def roles_of(h: IamTestApp, user_id: str) -> set[str]:
    return {role.id for role in (await h.store.list_user_roles([user_id]))[user_id]}


def only_denial(h: IamTestApp) -> AuditLogTable:
    [row] = denials(h.audit)
    return row


def resource_of(row: AuditLogTable) -> tuple[str | None, str | None, str | None]:
    return row.error_code, row.resource_type, row.resource_id


# ---------------------------------------------------------------- 防提权


async def test_manager_cannot_create_role_beyond_own_permissions(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        manager = await h.login_as("manager", permissions={MANAGE})
        body = {"name": "删人", "permissions": ["iam.user.delete", MANAGE]}
        resp = await manager.client.post(ROLES_URL, json=body)
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == "PRIVILEGE_ESCALATION"
        assert "iam.user.delete" in resp.json()["detail"]
        assert "删人" not in {role.name for role in await h.store.list_roles()}
        assert h.audit.rows == []
        denied = only_denial(h)
        assert (*resource_of(denied), denied.resource_name) == (
            "PRIVILEGE_ESCALATION",
            "role",
            None,
            "删人",
        )
        assert denied.summary == {
            "method": "POST",
            "path": ROLES_URL,
            "permissions": ["iam.user.delete"],
        }
        within = await manager.client.post(
            ROLES_URL, json={"name": "管角色", "permissions": [MANAGE]}
        )
        assert within.status_code == HTTPStatus.CREATED


async def test_manager_cannot_delete_or_edit_stronger_role(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        manager = await h.login_as("manager", permissions={MANAGE, "iam.user.read"})
        before = await h.store.get_role("role_auditor")
        deleted = await manager.client.delete(role_url("role_auditor"))
        # 只改说明也不行：改前的权限码同样要在自己权限之内
        edited = await manager.client.patch(role_url("role_auditor"), json={"description": "改"})
        for resp in (deleted, edited):
            assert resp.status_code == HTTPStatus.FORBIDDEN
            assert resp.json()["code"] == "PRIVILEGE_ESCALATION"
        assert await h.store.get_role("role_auditor") == before
        assert h.audit.rows == []
        rows = denials(h.audit)
        assert [(*resource_of(row), row.resource_name) for row in rows] == [
            ("PRIVILEGE_ESCALATION", "role", "role_auditor", "审计员")
        ] * 2
        assert rows[0].summary["permissions"] == ["audit.log.export", "audit.log.read"]


async def test_manager_cannot_add_codes_they_lack(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        manager = await h.login_as("manager", permissions={MANAGE, "model.read"})
        role = await new_role(h, "运营", "model.read")
        body = {"permissions": ["model.read", "model.manage"]}
        resp = await manager.client.patch(role_url(role.id), json=body)
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == "PRIVILEGE_ESCALATION"
        assert await h.store.get_role(role.id) == role
        assert only_denial(h).summary["permissions"] == ["model.manage"]
        narrowed = await manager.client.patch(role_url(role.id), json={"permissions": []})
        assert narrowed.status_code == HTTPStatus.OK


async def test_assigner_cannot_grant_stronger_role(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        assigner = await h.login_as("assigner", permissions={ASSIGN})
        bob = await h.store.seed_user("bob")
        posted = await assigner.client.post(
            bindings_url("role_admin"), json=subject_body(user_of(bob.id))
        )
        put = await assigner.client.put(user_roles_url(bob.id), json={"role_ids": ["role_admin"]})
        for resp in (posted, put):
            assert resp.status_code == HTTPStatus.FORBIDDEN
            assert resp.json()["code"] == "PRIVILEGE_ESCALATION"
        assert await roles_of(h, bob.id) == set()
        assert h.audit.rows == []
        rows = denials(h.audit)
        assert [resource_of(row) for row in rows] == [
            ("PRIVILEGE_ESCALATION", "role", "role_admin")
        ] * 2
        assert (rows[0].summary["subject_type"], rows[0].summary["subject_id"]) == ("user", bob.id)


async def test_assigner_cannot_revoke_department_role_beyond_own(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        assigner = await h.login_as("assigner", permissions={ASSIGN})
        group = await h.store.create_group(NewGroup(name="研发"))
        await h.store.add_role_binding(binding("role_builder", group_of(group.id)))
        resp = await assigner.client.delete(binding_url("role_builder", group_of(group.id)))
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == "PRIVILEGE_ESCALATION"
        assert len(await h.store.list_role_bindings("role_builder")) == 1
        assert resource_of(only_denial(h)) == ("PRIVILEGE_ESCALATION", "role", "role_builder")


# ---------------------------------------------------------------- 自己与层级


@pytest.mark.parametrize("super_admin", [False, True], ids=["admin", "super-admin"])
async def test_cannot_change_own_roles(test_settings: Settings, super_admin: bool) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        me = await h.login_as("me", permissions={ASSIGN, *BUILDER_CODES}, super_admin=super_admin)
        mine = await roles_of(h, me.user.id)
        own_role = SUPER_ADMIN_ROLE_ID if super_admin else next(iter(mine))
        responses = [
            await me.client.post(
                bindings_url("role_builder"), json=subject_body(user_of(me.user.id))
            ),
            await me.client.put(user_roles_url(me.user.id), json={"role_ids": []}),
            await me.client.delete(binding_url(own_role, user_of(me.user.id))),
        ]
        for resp in responses:
            assert resp.status_code == HTTPStatus.FORBIDDEN
            assert resp.json()["code"] == "SELF_MODIFICATION_FORBIDDEN"
        assert await roles_of(h, me.user.id) == mine
        assert h.audit.rows == []
        rows = denials(h.audit)
        assert [resource_of(row) for row in rows] == [
            ("SELF_MODIFICATION_FORBIDDEN", "user", me.user.id)
        ] * 3


async def test_cannot_change_roles_of_higher_ranked_user(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        assigner = await h.login_as("assigner", permissions={ASSIGN, *BUILDER_CODES})
        carol = await h.store.seed_user("carol", role_ids=["role_auditor"])
        responses = [
            await assigner.client.put(user_roles_url(carol.id), json={"role_ids": []}),
            await assigner.client.post(
                bindings_url("role_builder"), json=subject_body(user_of(carol.id))
            ),
            await assigner.client.delete(binding_url("role_auditor", user_of(carol.id))),
        ]
        for resp in responses:
            assert resp.status_code == HTTPStatus.FORBIDDEN
            assert resp.json()["code"] == "TARGET_OUTRANKS_ACTOR"
        assert await roles_of(h, carol.id) == {"role_auditor"}
        rows = denials(h.audit)
        assert [resource_of(row) for row in rows] == [
            ("TARGET_OUTRANKS_ACTOR", "user", carol.id)
        ] * 3
        assert rows[1].summary["role_id"] == "role_builder"


async def test_rank_counts_roles_inherited_from_departments(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        assigner = await h.login_as("assigner", permissions={ASSIGN, "model.read"})
        center = await h.store.create_group(NewGroup(name="总部"))
        team = await h.store.create_group(NewGroup(name="平台", parent_id=center.id))
        await h.store.add_role_binding(binding("role_builder", group_of(center.id)))
        dave = await h.store.seed_user("dave", group_ids=[team.id])
        ops = await new_role(h, "运营", "model.read")
        resp = await assigner.client.post(bindings_url(ops.id), json=subject_body(user_of(dave.id)))
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == "TARGET_OUTRANKS_ACTOR"
        assert await roles_of(h, dave.id) == set()


async def test_only_super_admin_manages_super_admin_accounts(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions=PERMISSION_CODES)
        root = await h.store.seed_user("root", role_ids=[SUPER_ADMIN_ROLE_ID])
        body = {"role_ids": [SUPER_ADMIN_ROLE_ID, "role_builder"]}
        resp = await admin.client.put(user_roles_url(root.id), json=body)
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == "TARGET_OUTRANKS_ACTOR"
        assert await roles_of(h, root.id) == {SUPER_ADMIN_ROLE_ID}


# ---------------------------------------------------------------- 超级管理员角色


async def test_only_super_admin_grants_or_revokes_super_admin(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions=PERMISSION_CODES)
        bob = await h.store.seed_user("bob")
        root = await h.store.seed_user("root", role_ids=[SUPER_ADMIN_ROLE_ID])
        responses = [
            await admin.client.post(
                bindings_url(SUPER_ADMIN_ROLE_ID), json=subject_body(user_of(bob.id))
            ),
            await admin.client.put(
                user_roles_url(bob.id), json={"role_ids": [SUPER_ADMIN_ROLE_ID]}
            ),
            await admin.client.delete(binding_url(SUPER_ADMIN_ROLE_ID, user_of(root.id))),
        ]
        for resp in responses:
            assert resp.status_code == HTTPStatus.FORBIDDEN
            assert resp.json()["code"] == "SUPER_ADMIN_ONLY"
        assert await h.store.count_active_super_admins() == 1
        assert await roles_of(h, bob.id) == set()
        assert h.audit.rows == []
        rows = denials(h.audit)
        assert [(*resource_of(row), row.resource_name) for row in rows] == [
            ("SUPER_ADMIN_ONLY", "role", SUPER_ADMIN_ROLE_ID, "超级管理员")
        ] * 3


async def test_super_admin_grants_and_revokes_super_admin(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        bob = await h.store.seed_user("bob")
        url = bindings_url(SUPER_ADMIN_ROLE_ID)
        granted = await root.client.post(url, json=subject_body(user_of(bob.id)))
        assert granted.status_code == HTTPStatus.NO_CONTENT
        assert await h.store.count_active_super_admins() == 2
        revoked = await root.client.delete(binding_url(SUPER_ADMIN_ROLE_ID, user_of(bob.id)))
        assert revoked.status_code == HTTPStatus.NO_CONTENT
        assert await h.store.count_active_super_admins() == 1
        assert [row.action for row in h.audit.rows] == ["iam.role.bind", "iam.role.unbind"]


async def test_super_admin_role_cannot_go_to_department(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        group = await h.store.create_group(NewGroup(name="研发"))
        url = bindings_url(SUPER_ADMIN_ROLE_ID)
        resp = await root.client.post(url, json=subject_body(group_of(group.id)))
        assert resp.status_code == HTTPStatus.CONFLICT
        assert resp.json()["code"] == "GROUP_BINDING_NOT_ALLOWED"
        assert (await h.store.count_bindings_by_role())[SUPER_ADMIN_ROLE_ID].groups == 0


@pytest.mark.parametrize("route", ["delete-binding", "put-user-roles"])
async def test_revoking_last_active_super_admin_is_409(test_settings: Settings, route: str) -> None:
    """两个超级管理员同时撤销对方：加锁后重新计数，后拿到锁的请求看到只剩一个，拒绝。"""
    store = ConcurrentRevokeStore()
    async with build_iam_app(router, settings=test_settings, store=store) as h:
        root = await h.login_as("root", super_admin=True)
        other = await h.store.seed_user("other", role_ids=[SUPER_ADMIN_ROLE_ID])
        store.revoke_on_lock = root.user.id
        if route == "delete-binding":
            resp = await root.client.delete(binding_url(SUPER_ADMIN_ROLE_ID, user_of(other.id)))
        else:
            resp = await root.client.put(user_roles_url(other.id), json={"role_ids": []})
        assert resp.status_code == HTTPStatus.CONFLICT
        assert resp.json()["code"] == "LAST_SUPER_ADMIN"
        assert await roles_of(h, other.id) == {SUPER_ADMIN_ROLE_ID}
        assert await h.store.count_active_super_admins() == 1
        assert h.audit.rows == []


async def test_disabled_super_admin_can_be_revoked(test_settings: Settings) -> None:
    """停用的超级管理员本来就不计入「启用中」，撤掉他不会少一个。"""
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        idle = await h.store.seed_user(
            "idle", status=UserStatus.DISABLED, role_ids=[SUPER_ADMIN_ROLE_ID]
        )
        resp = await root.client.delete(binding_url(SUPER_ADMIN_ROLE_ID, user_of(idle.id)))
        assert resp.status_code == HTTPStatus.NO_CONTENT
        assert await roles_of(h, idle.id) == set()


async def test_system_role_cannot_be_edited_or_deleted(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        before = await h.store.get_role(SUPER_ADMIN_ROLE_ID)
        url = role_url(SUPER_ADMIN_ROLE_ID)
        responses = [
            await root.client.patch(url, json={"name": "随便"}),
            await root.client.patch(url, json={"permissions": ["model.read"]}),
            await root.client.delete(url),
        ]
        for resp in responses:
            assert resp.status_code == HTTPStatus.CONFLICT
            assert resp.json()["code"] == "SYSTEM_ROLE_IMMUTABLE"
        assert await h.store.get_role(SUPER_ADMIN_ROLE_ID) == before
        assert h.audit.rows == []


# ---------------------------------------------------------------- 部门绑定


async def test_department_gets_only_group_bindable_roles(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        group = await h.store.create_group(NewGroup(name="研发"))
        payload = subject_body(group_of(group.id))
        rejected = await root.client.post(bindings_url("role_auditor"), json=payload)
        assert rejected.status_code == HTTPStatus.CONFLICT
        assert rejected.json()["code"] == "GROUP_BINDING_NOT_ALLOWED"
        assert "audit.log.read" in rejected.json()["detail"]
        accepted = await root.client.post(bindings_url("role_builder"), json=payload)
        assert accepted.status_code == HTTPStatus.NO_CONTENT
        counts = await h.store.count_bindings_by_role()
        assert (counts["role_auditor"].groups, counts["role_builder"].groups) == (0, 1)


async def test_department_bound_role_cannot_gain_personal_codes(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        group = await h.store.create_group(NewGroup(name="研发"))
        await h.store.add_role_binding(binding("role_builder", group_of(group.id)))
        before = await h.store.get_role("role_builder")
        widened = {"permissions": [*sorted(BUILDER_CODES), "iam.user.read"]}
        resp = await root.client.patch(role_url("role_builder"), json=widened)
        assert resp.status_code == HTTPStatus.CONFLICT
        assert resp.json()["code"] == "GROUP_BINDING_CONFLICT"
        assert await h.store.get_role("role_builder") == before
        assert h.audit.rows == []
        narrowed = await root.client.patch(
            role_url("role_builder"), json={"permissions": ["model.read"]}
        )
        assert narrowed.status_code == HTTPStatus.OK


async def test_user_only_role_can_gain_personal_codes(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        await h.store.seed_user("bob", role_ids=["role_builder"])
        widened = {"permissions": [*sorted(BUILDER_CODES), "iam.user.read"]}
        resp = await root.client.patch(role_url("role_builder"), json=widened)
        assert resp.status_code == HTTPStatus.OK
        assert "iam.user.read" in resp.json()["permissions"]


# ---------------------------------------------------------------- 整体替换的原子性


@pytest.mark.parametrize(
    ("role_ids", "code"),
    [
        pytest.param(["role_builder", "role_admin"], "PRIVILEGE_ESCALATION", id="escalation"),
        pytest.param(["role_builder", SUPER_ADMIN_ROLE_ID], "SUPER_ADMIN_ONLY", id="super-admin"),
    ],
)
async def test_set_user_roles_is_all_or_nothing(
    test_settings: Settings, role_ids: list[str], code: str
) -> None:
    """本来要新增 role_builder、撤销「运营」，夹了一个违规的角色：整个请求什么都不改。"""
    store = RecordingStore()
    async with build_iam_app(router, settings=test_settings, store=store) as h:
        assigner = await h.login_as("assigner", permissions={ASSIGN, *BUILDER_CODES})
        ops = await new_role(h, "运营", "model.read")
        bob = await h.store.seed_user("bob", role_ids=[ops.id])
        store.binding_writes.clear()
        resp = await assigner.client.put(user_roles_url(bob.id), json={"role_ids": role_ids})
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == code
        assert await roles_of(h, bob.id) == {ops.id}
        assert store.binding_writes == []
        assert h.audit.rows == []
        assert resource_of(only_denial(h))[:2] == (code, "role")


# ---------------------------------------------------------------- 即时生效


async def test_role_changes_apply_to_the_next_request(test_settings: Settings) -> None:
    async with build_iam_app(router, probe, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        bob = await h.login_as("bob")
        assert (await bob.client.get(AUDIT_PROBE_URL)).status_code == HTTPStatus.FORBIDDEN
        bound = await root.client.post(
            bindings_url("role_auditor"), json=subject_body(user_of(bob.user.id))
        )
        assert bound.status_code == HTTPStatus.NO_CONTENT
        assert (await bob.client.get(AUDIT_PROBE_URL)).status_code == HTTPStatus.OK
        unbound = await root.client.delete(binding_url("role_auditor", user_of(bob.user.id)))
        assert unbound.status_code == HTTPStatus.NO_CONTENT
        assert (await bob.client.get(AUDIT_PROBE_URL)).status_code == HTTPStatus.FORBIDDEN


async def test_department_role_reaches_members_of_sub_departments(
    test_settings: Settings,
) -> None:
    async with build_iam_app(router, probe, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        center = await h.store.create_group(NewGroup(name="研发中心"))
        team = await h.store.create_group(NewGroup(name="平台部", parent_id=center.id))
        bob = await h.login_as("bob", group_ids=[team.id])
        assert (await bob.client.get(MODEL_PROBE_URL)).status_code == HTTPStatus.FORBIDDEN
        resp = await root.client.post(
            bindings_url("role_builder"), json=subject_body(group_of(center.id))
        )
        assert resp.status_code == HTTPStatus.NO_CONTENT
        assert (await bob.client.get(MODEL_PROBE_URL)).status_code == HTTPStatus.OK
