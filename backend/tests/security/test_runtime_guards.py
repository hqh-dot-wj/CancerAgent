"""运行接口的守卫（不连数据库，docs/design/agent-v1.md 第 8 节）。

- 调试运行的新建、列表要对智能体有 edit：别人的、不存在的、不是合法 UUID 的一律 404，
  只有查看、使用级的 403 并记拒绝审计；
- 运行详情、事件流、步骤、产出文件、取消、确认、人工输入只要求登录，谁能看、谁能处理在接口里
  按运行判断（PG 测试）；
- 未登录 401；运行时没装配时 503，不会落到别的错误上。

过了守卫的请求会碰到占位的数据库会话，所以这里只测拒绝和装配缺失。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from http import HTTPStatus

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts

from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.iam.deps import guard_label
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord, UserRecord
from app.iam.resources import ResourceRef
from app.runtime.router import RUNTIME_API_PREFIX, router
from tests.helpers.iam_app import IamTestApp, LoggedIn, attach_iam_test_state

pytestmark = pytest.mark.security

AGENT = ResourceType.AGENT
AGENT_ID = str(uuid.uuid4())
RUN_ID = str(uuid.uuid4())
STEP_ID = str(uuid.uuid4())
FILE_ID = f"rf_{uuid.uuid4().hex}"
DEBUG_RUNS = "/agents/{agent_id}/debug-runs"
RUN_ROUTES = (
    ("GET", "/runs/{run_id}"),
    ("GET", "/runs/{run_id}/events"),
    ("GET", "/runs/{run_id}/files/{file_id}"),
    ("GET", "/runs/{run_id}/steps"),
    ("GET", "/runs/{run_id}/steps/{step_id}"),
    ("GET", "/runs/{run_id}/variables"),
    ("POST", "/runs/{run_id}/cancel"),
    ("POST", "/runs/{run_id}/confirmations"),
    ("POST", "/runs/{run_id}/human-inputs"),
)
EXPECTED_GUARDS = {
    ("POST", DEBUG_RUNS): "resource:agent:edit",
    ("GET", DEBUG_RUNS): "resource:agent:edit",
    **{route: "authenticated" for route in RUN_ROUTES},
}
DEBUG_BODY = {"draft_revision": 1, "inputs": {"query": "你好"}}


def _url(template: str, agent_id: str = AGENT_ID) -> str:
    path = template.format(agent_id=agent_id, run_id=RUN_ID, step_id=STEP_ID, file_id=FILE_ID)
    return RUNTIME_API_PREFIX + path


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


async def _granted(harness: IamTestApp, username: str, level: Level) -> LoggedIn:
    who = await harness.login_as(username)
    await _grant(harness, who.user, level)
    return who


async def _owner(harness: IamTestApp) -> LoggedIn:
    owner = await harness.login_as("owner", permissions={"agent.create"})
    harness.resolver(AGENT).add(ResourceRef(AGENT, AGENT_ID, owner_id=owner.user.id, name="客服"))
    return owner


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
        path = (ctx.path or "").removeprefix(RUNTIME_API_PREFIX)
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
        assert resource_guards == expected, route


async def test_anonymous_requests_are_401(harness: IamTestApp) -> None:
    anonymous = harness.client()
    for method, template in EXPECTED_GUARDS:
        response = await anonymous.request(method, _url(template))
        assert response.status_code == HTTPStatus.UNAUTHORIZED, template


async def test_other_peoples_agents_are_404_for_debug_runs(harness: IamTestApp) -> None:
    owner = await _owner(harness)
    stranger = await harness.login_as("stranger", permissions={"agent.create"})
    for method in ("GET", "POST"):
        response = await stranger.client.request(method, _url(DEBUG_RUNS), json=DEBUG_BODY)
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert response.json()["code"] == "RESOURCE_NOT_FOUND"
        for agent_id in (str(uuid.uuid4()), "not-a-uuid"):
            missing = await owner.client.request(
                method, _url(DEBUG_RUNS, agent_id), json=DEBUG_BODY
            )
            assert missing.status_code == HTTPStatus.NOT_FOUND
    assert not [row for row in harness.audit.detached_rows if row.action == "authz.denied"]


@pytest.mark.parametrize("level", [Level.VIEW, Level.USE])
async def test_view_or_use_level_cannot_debug(harness: IamTestApp, level: Level) -> None:
    await _owner(harness)
    who = await _granted(harness, "limited", level)
    for method in ("POST", "GET"):
        response = await who.client.request(method, _url(DEBUG_RUNS), json=DEBUG_BODY)
        assert response.status_code == HTTPStatus.FORBIDDEN, method
        assert response.json()["code"] == "PERMISSION_DENIED"
    denied = [row for row in harness.audit.detached_rows if row.action == "authz.denied"]
    assert len(denied) == len(("POST", "GET"))
    assert {row.resource_id for row in denied} == {AGENT_ID}


async def test_missing_runtime_is_503_not_a_crash(harness: IamTestApp) -> None:
    await _owner(harness)
    editor = await _granted(harness, "editor", Level.EDIT)
    response = await editor.client.post(_url(DEBUG_RUNS), json=DEBUG_BODY)
    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert response.json()["code"] == "RUNTIME_UNINITIALIZED"
