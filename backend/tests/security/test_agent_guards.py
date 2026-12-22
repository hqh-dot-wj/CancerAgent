"""智能体接口的守卫（不连数据库，docs/design/agent-v1.md 第 8、11.1 节）。

- 每个接口挂的守卫：列表只要求登录（可见性在 SQL 里过滤），新建要 agent.create，其余按资源动作；
- 未登录 401；别人的智能体（没有任何动作）、不存在的、不是合法 UUID 的，一律 404；
- 只有查看级授权的人不能保存草稿、发布、回滚、覆盖草稿，缺动作 403 并记拒绝审计；
- 「能管不能看」：只有 agent.manage_any 的人看不了、改不了、发布不了（删除放行，见 PG 测试）。

过了守卫的请求会碰到占位的数据库会话并当场报错，所以这里只测拒绝。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts

from app.agent.api.agents import COLLECTION_PATH
from app.agent.router import AGENT_API_PREFIX, router
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.iam.deps import guard_label
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord, UserRecord
from app.iam.resources import ResourceRef
from tests.helpers.iam_app import IamTestApp, LoggedIn, attach_iam_test_state

pytestmark = pytest.mark.security

AGENT = ResourceType.AGENT
AGENT_ID = str(uuid.uuid4())
UNKNOWN_ID = str(uuid.uuid4())
VERSION_ID = str(uuid.uuid4())
NODE_ID = "agent"


@dataclass(frozen=True)
class RouteCase:
    method: str
    template: str
    action: str

    def url(self, agent_id: str = AGENT_ID) -> str:
        path = self.template.format(agent_id=agent_id, version_id=VERSION_ID, node_id=NODE_ID)
        return AGENT_API_PREFIX + path


VIEW = RouteCase("GET", "/{agent_id}", "listed")  # 详情页基本信息：有任一动作就给
UPDATE = RouteCase("PATCH", "/{agent_id}", "edit")
DELETE = RouteCase("DELETE", "/{agent_id}", "delete")
GET_DRAFT = RouteCase("GET", "/{agent_id}/draft", "view")
PUT_DRAFT = RouteCase("PUT", "/{agent_id}/draft", "edit")
DRAFT_ISSUES = RouteCase("GET", "/{agent_id}/draft/issues", "edit")
NODE_REFS = RouteCase("GET", "/{agent_id}/draft/nodes/{node_id}/refs", "edit")  # 单节点试跑的表单
PUBLISH = RouteCase("POST", "/{agent_id}/publish", "publish")
VERSIONS = RouteCase("GET", "/{agent_id}/versions", "view")
VERSION = RouteCase("GET", "/{agent_id}/versions/{version_id}", "view")
ROLLBACK = RouteCase("POST", "/{agent_id}/rollback", "publish")
RESTORE = RouteCase("POST", "/{agent_id}/versions/{version_id}/restore-draft", "edit")
IO_SCHEMA = RouteCase("GET", "/{agent_id}/io-schema", "use")  # 子流程、智能体工具选目标（M2.4）
AGENT_ROUTES = (
    VIEW,
    UPDATE,
    DELETE,
    GET_DRAFT,
    PUT_DRAFT,
    DRAFT_ISSUES,
    NODE_REFS,
    PUBLISH,
    VERSIONS,
    VERSION,
    ROLLBACK,
    RESTORE,
    IO_SCHEMA,
)
READ_ROUTES = tuple(case for case in AGENT_ROUTES if case.action == "view")
WRITE_ROUTES = tuple(case for case in AGENT_ROUTES if case.action in {"edit", "publish"})

EXPECTED_GUARDS = {
    ("GET", COLLECTION_PATH): "authenticated",
    ("POST", COLLECTION_PATH): "permission:agent.create",
    **{(case.method, case.template): f"resource:agent:{case.action}" for case in AGENT_ROUTES},
}


@dataclass(frozen=True)
class Actors:
    owner: LoggedIn
    stranger: LoggedIn
    viewer: LoggedIn
    user: LoggedIn  # 使用级：能在对话里用，不能看配置以外的东西
    editor: LoggedIn
    manager: LoggedIn  # 只有 agent.manage_any


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    harness = attach_iam_test_state(app, settings=test_settings)
    try:
        yield harness
    finally:
        await harness.aclose()


async def _grant(harness: IamTestApp, user: UserRecord, level: Level) -> None:
    await harness.store.upsert_resource_grant(
        GrantRecord(
            resource_type=AGENT,
            resource_id=AGENT_ID,
            subject=Subject(SubjectType.USER, user.id),
            level=level,
            granted_by=None,
            granted_at=datetime.now(UTC),
        )
    )


async def _seed(harness: IamTestApp) -> Actors:
    owner = await harness.login_as("owner", permissions={"agent.create"})
    harness.resolver(AGENT).add(ResourceRef(AGENT, AGENT_ID, owner_id=owner.user.id, name="客服"))
    levels = {"viewer": Level.VIEW, "user": Level.USE, "editor": Level.EDIT}
    granted = {}
    for username, level in levels.items():
        granted[username] = await harness.login_as(username)
        await _grant(harness, granted[username].user, level)
    return Actors(
        owner=owner,
        stranger=await harness.login_as("stranger", permissions={"agent.create"}),
        manager=await harness.login_as("manager", permissions={"agent.manage_any"}),
        **granted,
    )


async def _assert_rejected(
    who: LoggedIn, case: RouteCase, status: HTTPStatus, code: str, *, agent_id: str = AGENT_ID
) -> None:
    """不带请求体：守卫在解析请求体之前执行，拒绝的结果和请求体无关。"""
    response = await who.client.request(case.method, case.url(agent_id))
    assert response.status_code == status, (case, response.text)
    assert response.json()["code"] == code, case


def _route_guards(harness: IamTestApp) -> dict[tuple[str, str], set[str]]:
    found: dict[tuple[str, str], set[str]] = {}
    for ctx in iter_route_contexts(harness.app.routes):
        if not isinstance(ctx.original_route, APIRoute):
            continue
        labels: set[str] = set()
        pending = [ctx.dependant]
        while pending:
            current = pending.pop()
            label = guard_label(current.call) if current.call is not None else None
            if label is not None:
                labels.add(label)
            pending.extend(current.dependencies)
        path = (ctx.path or "").removeprefix(AGENT_API_PREFIX)
        for method in ctx.methods:
            found[(method, path)] = labels
    return found


async def test_every_route_carries_the_expected_guard(harness: IamTestApp) -> None:
    guards = _route_guards(harness)
    assert set(guards) == set(EXPECTED_GUARDS)
    for route, label in EXPECTED_GUARDS.items():
        assert label in guards[route], route
        resource_guards = {item for item in guards[route] if item.startswith("resource:")}
        expected = {label} if label.startswith("resource:") else set()
        assert resource_guards == expected, route  # 只挂一个资源守卫，不会被别的动作放行


async def test_anonymous_requests_are_401(harness: IamTestApp) -> None:
    anonymous = harness.client()
    for method in ("GET", "POST"):
        response = await anonymous.request(method, AGENT_API_PREFIX)
        assert response.status_code == HTTPStatus.UNAUTHORIZED
    for case in AGENT_ROUTES:
        response = await anonymous.request(case.method, case.url())
        assert response.status_code == HTTPStatus.UNAUTHORIZED, case


async def test_other_peoples_agents_are_always_404(harness: IamTestApp) -> None:
    actors = await _seed(harness)
    for case in AGENT_ROUTES:
        await _assert_rejected(actors.stranger, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND")
        # 不存在的、不是合法 UUID 的 id，对所有者也是 404
        for agent_id in (UNKNOWN_ID, "not-a-uuid"):
            await _assert_rejected(
                actors.owner, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", agent_id=agent_id
            )
    # 拒绝访问不记审计：404 不暴露资源是否存在
    assert not [row for row in harness.audit.detached_rows if row.action == "authz.denied"]


async def test_view_only_cannot_save_or_publish(harness: IamTestApp) -> None:
    actors = await _seed(harness)
    for case in (*WRITE_ROUTES, DELETE):
        await _assert_rejected(actors.viewer, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    denied = [row for row in harness.audit.detached_rows if row.action == "authz.denied"]
    assert len(denied) == len(WRITE_ROUTES) + 1
    assert {row.resource_id for row in denied} == {AGENT_ID}
    assert {row.summary["action"] for row in denied} == {"edit", "publish", "delete"}


async def test_use_level_cannot_open_the_editor(harness: IamTestApp) -> None:
    actors = await _seed(harness)
    for case in (*WRITE_ROUTES, DELETE):
        await _assert_rejected(actors.user, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")


async def test_editor_cannot_delete(harness: IamTestApp) -> None:
    actors = await _seed(harness)
    await _assert_rejected(actors.editor, DELETE, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")


async def test_manage_any_cannot_read_edit_or_publish(harness: IamTestApp) -> None:
    """基本信息（VIEW）放行，好让详情页只显示授权和删除；草稿、版本、写操作都 403。"""
    actors = await _seed(harness)
    assert VIEW not in READ_ROUTES
    for case in (*READ_ROUTES, *WRITE_ROUTES):
        await _assert_rejected(actors.manager, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")


async def test_io_schema_needs_use(harness: IamTestApp) -> None:
    """子流程、智能体工具选目标（第 28.4 节）：只能看的人、只能管的人都不能拿来调用。"""
    actors = await _seed(harness)
    for who in (actors.viewer, actors.manager):
        await _assert_rejected(who, IO_SCHEMA, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    denied = [row for row in harness.audit.detached_rows if row.action == "authz.denied"]
    assert {row.summary["action"] for row in denied} == {"use"}


async def test_create_requires_the_permission_code(harness: IamTestApp) -> None:
    actors = await _seed(harness)
    response = await actors.viewer.client.post(AGENT_API_PREFIX, json={"name": "x", "kind": "chat"})
    assert response.status_code == HTTPStatus.FORBIDDEN
    assert response.json()["code"] == "PERMISSION_DENIED"
    denied = [row for row in harness.audit.detached_rows if row.action == "authz.denied"]
    assert [row.summary.get("permission") for row in denied] == ["agent.create"]
