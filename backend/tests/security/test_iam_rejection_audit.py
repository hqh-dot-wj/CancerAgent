"""安全相关的业务规则拒绝都记一条失败审计（设计 4、8.1）。

- 系统角色改、删（SYSTEM_ROLE_IMMUTABLE）、部门绑定（GROUP_BINDING_NOT_ALLOWED、
  GROUP_BINDING_CONFLICT）、撤掉最后一个超级管理员（LAST_SUPER_ADMIN）：outcome=failure、
  error_code 为错误码、action 为被拒绝的那个动作，资源列是被操作的角色；
- 都走 app.core.audit.record_rejection：独立事务写入，请求随后回滚也不丢（PG 上的持久化见
  tests/integration/test_iam_roles_pg.py）；同一人对同一对象的同一拒绝一分钟内只记一条；
- 停用、删除最后一个超级管理员（LAST_SUPER_ADMIN），删除用户时转移对象无效
  （INVALID_TRANSFER_TARGET）同样记，资源列是被操作的用户；
- 普通冲突（重名）不记；单个资源转移对象无效见 tests/unit/test_iam_grants_api.py。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest
from starlette.requests import Request

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditOutcome, record_rejection
from app.core.config import Settings
from app.iam.accounts import LAST_SUPER_ADMIN
from app.iam.api.roles import router as roles_router
from app.iam.errors import conflict
from app.iam.group_service import AdminContext, reject
from app.iam.permissions import SUPER_ADMIN_ROLE_ID
from app.iam.ports import NewGroup
from app.iam.principal import Principal
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.iam_app import IamTestApp, build_iam_app
from tests.helpers.iam_roles_support import (
    BUILDER_CODES,
    ROLES_URL,
    ConcurrentRevokeStore,
    binding,
    binding_url,
    bindings_url,
    group_of,
    role_url,
    subject_body,
    user_of,
    user_roles_url,
)
from tests.helpers.iam_users_support import GROUPS_URL, user_url
from tests.helpers.iam_users_support import ROUTERS as USER_ROUTERS

pytestmark = pytest.mark.security

FAILURE = AuditOutcome.FAILURE.value


@pytest.fixture
async def h(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    async with build_iam_app(roles_router, *USER_ROUTERS, settings=test_settings) as harness:
        yield harness


def failures(h: IamTestApp) -> list[tuple[str, str | None, str | None, str | None]]:
    """独立事务记下的失败审计：（动作, 错误码, 资源类型, 资源 id）。"""
    return [
        (row.action, row.error_code, row.resource_type, row.resource_id)
        for row in h.audit.detached_rows
        if row.outcome == FAILURE
    ]


async def test_system_role_edit_and_delete_are_audited(h: IamTestApp) -> None:
    root = await h.login_as("root", super_admin=True)
    url = role_url(SUPER_ADMIN_ROLE_ID)
    for _ in range(2):
        resp = await root.client.patch(url, json={"name": "随便"})
        assert resp.json()["code"] == "SYSTEM_ROLE_IMMUTABLE"
    resp = await root.client.patch(url, json={"permissions": ["model.read"]})
    assert resp.json()["code"] == "SYSTEM_ROLE_IMMUTABLE"
    resp = await root.client.delete(url)
    assert resp.json()["code"] == "SYSTEM_ROLE_IMMUTABLE"

    # 同一人、同一动作、同一角色、同一错误码一分钟一条：三次 PATCH 只留一条
    code = "SYSTEM_ROLE_IMMUTABLE"
    assert failures(h) == [
        ("iam.role.update", code, "role", SUPER_ADMIN_ROLE_ID),
        ("iam.role.delete", code, "role", SUPER_ADMIN_ROLE_ID),
    ]
    first = h.audit.detached_rows[0]
    assert (first.actor_id, first.actor_type, first.category) == (root.user.id, "user", "iam")
    assert first.resource_name == "超级管理员"
    assert h.audit.rows == []


async def test_non_bindable_role_to_department_is_audited(h: IamTestApp) -> None:
    root = await h.login_as("root", super_admin=True)
    group = await h.store.create_group(NewGroup(name="研发"))
    payload = subject_body(group_of(group.id))
    for role_id in ("role_auditor", SUPER_ADMIN_ROLE_ID):
        resp = await root.client.post(bindings_url(role_id), json=payload)
        assert (resp.status_code, resp.json()["code"]) == (
            HTTPStatus.CONFLICT,
            "GROUP_BINDING_NOT_ALLOWED",
        )
    code = "GROUP_BINDING_NOT_ALLOWED"
    assert failures(h) == [
        ("iam.role.bind", code, "role", "role_auditor"),
        ("iam.role.bind", code, "role", SUPER_ADMIN_ROLE_ID),
    ]
    summary = h.audit.detached_rows[0].summary
    assert summary is not None
    assert (summary["subject_type"], summary["subject_id"]) == ("group", group.id)
    assert "audit.log.read" in summary["permissions"]
    assert h.audit.rows == []


async def test_department_bound_role_gaining_personal_codes_is_audited(h: IamTestApp) -> None:
    root = await h.login_as("root", super_admin=True)
    group = await h.store.create_group(NewGroup(name="研发"))
    await h.store.add_role_binding(binding("role_builder", group_of(group.id)))
    widened = {"permissions": [*sorted(BUILDER_CODES), "iam.user.read"]}
    resp = await root.client.patch(role_url("role_builder"), json=widened)
    assert resp.json()["code"] == "GROUP_BINDING_CONFLICT"
    assert failures(h) == [("iam.role.update", "GROUP_BINDING_CONFLICT", "role", "role_builder")]
    assert h.audit.detached_rows[0].summary == {"permissions": ["iam.user.read"]}
    assert h.audit.rows == []


@pytest.mark.parametrize("route", ["delete-binding", "put-user-roles"])
async def test_revoking_last_super_admin_is_audited(test_settings: Settings, route: str) -> None:
    store = ConcurrentRevokeStore()
    async with build_iam_app(roles_router, settings=test_settings, store=store) as h:
        root = await h.login_as("root", super_admin=True)
        other = await h.store.seed_user("other", role_ids=[SUPER_ADMIN_ROLE_ID])
        store.revoke_on_lock = root.user.id
        if route == "delete-binding":
            resp = await root.client.delete(binding_url(SUPER_ADMIN_ROLE_ID, user_of(other.id)))
        else:
            resp = await root.client.put(user_roles_url(other.id), json={"role_ids": []})
        assert resp.json()["code"] == LAST_SUPER_ADMIN
        assert failures(h) == [("iam.role.unbind", LAST_SUPER_ADMIN, "role", SUPER_ADMIN_ROLE_ID)]
        summary = h.audit.detached_rows[0].summary
        assert summary is not None
        assert (summary["subject_type"], summary["subject_id"]) == ("user", other.id)


@pytest.mark.parametrize("route", ["disable", "delete"])
async def test_disabling_or_deleting_last_super_admin_is_audited(
    test_settings: Settings, route: str
) -> None:
    store = ConcurrentRevokeStore()
    async with build_iam_app(*USER_ROUTERS, settings=test_settings, store=store) as h:
        root = await h.login_as("root", super_admin=True)
        other = await h.store.seed_user("other", role_ids=[SUPER_ADMIN_ROLE_ID])
        # 两个超级管理员同时处理对方、对方先提交：本请求拿到锁之后再计数，只剩被操作的这一个
        store.revoke_on_lock = root.user.id
        if route == "disable":
            resp = await root.client.post(user_url(other.id, "disable"))
        else:
            resp = await root.client.delete(user_url(other.id))
        assert resp.json()["code"] == LAST_SUPER_ADMIN
        assert failures(h) == [(f"iam.user.{route}", LAST_SUPER_ADMIN, "user", other.id)]


async def test_invalid_transfer_target_on_user_delete_is_audited(h: IamTestApp) -> None:
    root = await h.login_as("root", super_admin=True)
    bob = await h.store.seed_user("bob")
    resp = await root.client.delete(user_url(bob.id), params={"transfer_to": bob.id})
    assert resp.json()["code"] == "INVALID_TRANSFER_TARGET"
    assert failures(h) == [("iam.user.delete", "INVALID_TRANSFER_TARGET", "user", bob.id)]
    assert h.audit.detached_rows[0].summary == {"transfer_to": bob.id}


async def test_ordinary_conflicts_are_not_audited(h: IamTestApp) -> None:
    root = await h.login_as("root", super_admin=True)
    body = {"name": "运营", "permissions": ["model.read"]}
    assert (await root.client.post(ROLES_URL, json=body)).status_code == HTTPStatus.CREATED
    resp = await root.client.post(ROLES_URL, json=body)
    assert resp.status_code == HTTPStatus.CONFLICT
    assert (await root.client.post(GROUPS_URL, json={"name": "研发"})).is_success
    resp = await root.client.post(GROUPS_URL, json={"name": "研发"})
    assert resp.json()["code"] == "GROUP_NAME_TAKEN"
    assert h.audit.detached_rows == []


# ---------------------------------------------------------------- 公共辅助


def event(resource_id: str = "role_x", *, actor_id: str = "usr_a") -> AuditEvent:
    actor = AuditActor(actor_id=actor_id, actor_type=ActorType.USER, actor_name="A")
    return AuditEvent(
        action="iam.role.update",
        category="iam",
        resource_type="role",
        resource_id=resource_id,
        resource_name="X",
        summary={"permissions": ["iam.user.read"]},
        actor=actor,
    )


async def test_record_rejection_writes_failure_and_throttles() -> None:
    audit = MemoryAuditSink()
    await record_rejection(audit, event(), error_code="SYSTEM_ROLE_IMMUTABLE")
    await record_rejection(audit, event(), error_code="SYSTEM_ROLE_IMMUTABLE")
    await record_rejection(audit, event(), error_code="GROUP_BINDING_CONFLICT")
    await record_rejection(audit, event("role_y"), error_code="SYSTEM_ROLE_IMMUTABLE")
    await record_rejection(audit, event(actor_id="usr_b"), error_code="SYSTEM_ROLE_IMMUTABLE")
    rows = audit.detached_rows
    assert [(r.actor_id, r.resource_id, r.error_code) for r in rows] == [
        ("usr_a", "role_x", "SYSTEM_ROLE_IMMUTABLE"),
        ("usr_a", "role_x", "GROUP_BINDING_CONFLICT"),
        ("usr_a", "role_y", "SYSTEM_ROLE_IMMUTABLE"),
        ("usr_b", "role_x", "SYSTEM_ROLE_IMMUTABLE"),
    ]
    assert {(r.action, r.outcome, r.category) for r in rows} == {
        ("iam.role.update", FAILURE, "iam")
    }
    assert rows[0].summary == {"permissions": ["iam.user.read"]}
    assert audit.rows == []


async def test_reject_helper_records_the_rejected_action(h: IamTestApp) -> None:
    """给用户服务用的适配层（停用、删除最后一个超级管理员等）：记失败审计，原样返回错误。"""
    principal = Principal("usr_actor", "actor", "操作人", permissions=frozenset())
    request = Request({"type": "http", "method": "POST", "path": "/x", "headers": []})
    ctx = AdminContext(
        request=request, principal=principal, store=h.store, audit=h.audit, sessions=h.sessions
    )
    error = conflict(LAST_SUPER_ADMIN, "至少要保留一个启用中的超级管理员")
    returned = await reject(
        ctx,
        error,
        action="iam.user.disable",
        resource_type="user",
        resource_id="usr_root",
        resource_name="root",
        summary={"status": "disabled"},
    )
    assert returned is error
    [row] = h.audit.detached_rows
    assert (row.action, row.outcome, row.error_code) == (
        "iam.user.disable",
        FAILURE,
        LAST_SUPER_ADMIN,
    )
    assert (row.resource_type, row.resource_id, row.resource_name) == ("user", "usr_root", "root")
    assert (row.actor_id, row.actor_name, row.summary) == (
        "usr_actor",
        "操作人",
        {"status": "disabled"},
    )
