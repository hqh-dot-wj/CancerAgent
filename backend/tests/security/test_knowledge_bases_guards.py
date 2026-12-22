"""知识库接口的守卫（不连数据库）：每个接口挂的守卫、未登录 401、没有任何动作 404、缺动作 403。

「能管不能看」：只有 knowledge.manage_any 的人看不了、改不了知识库（删除放行，见 PG 路由测试）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest

from app.core.config import Settings
from app.knowledge.api.bases import COLLECTION_PATH, MODEL_DEFAULTS_PATH
from tests.helpers.iam_app import IamTestApp
from tests.helpers.knowledge_bases_guards import (
    KB_ID,
    UNKNOWN_KB_ID,
    RouteCase,
    assert_rejected,
    build_guard_app,
    route_guards,
    seed_actors,
)

pytestmark = pytest.mark.security

VIEW = RouteCase("GET", "/{kb_id}", "view")
UPDATE = RouteCase("PATCH", "/{kb_id}", "edit")
REINDEX = RouteCase("POST", "/{kb_id}/reindex", "edit")
DELETE = RouteCase("DELETE", "/{kb_id}", "delete")
KB_ROUTES = (VIEW, UPDATE, REINDEX, DELETE)

DOCUMENT = "/{kb_id}/documents/{document_id}"
# K2b 的全部接口 → 守卫标签。列表、平台默认模型只要求登录，列表的可见性在 SQL 里过滤
EXPECTED_GUARDS = {
    ("GET", COLLECTION_PATH): "authenticated",
    ("POST", COLLECTION_PATH): "permission:knowledge.create",
    ("GET", MODEL_DEFAULTS_PATH): "authenticated",
    ("GET", "/{kb_id}"): "resource:knowledge_base:listed",
    ("PATCH", "/{kb_id}"): "resource:knowledge_base:edit",
    ("DELETE", "/{kb_id}"): "resource:knowledge_base:delete",
    ("POST", "/{kb_id}/reindex"): "resource:knowledge_base:edit",
    ("POST", "/{kb_id}/documents/uploads"): "resource:knowledge_base:edit",
    ("GET", "/{kb_id}/documents"): "resource:knowledge_base:view",
    ("GET", DOCUMENT): "resource:knowledge_base:view",
    ("PATCH", DOCUMENT): "resource:knowledge_base:edit",
    ("GET", f"{DOCUMENT}/paragraphs"): "resource:knowledge_base:view",
    ("POST", f"{DOCUMENT}/complete"): "resource:knowledge_base:edit",
    ("POST", f"{DOCUMENT}/retry"): "resource:knowledge_base:edit",
    ("POST", f"{DOCUMENT}/reindex"): "resource:knowledge_base:edit",
    ("POST", f"{DOCUMENT}/enable"): "resource:knowledge_base:edit",
    ("POST", f"{DOCUMENT}/disable"): "resource:knowledge_base:edit",
    ("DELETE", DOCUMENT): "resource:knowledge_base:edit",
    ("GET", "/{kb_id}/terms"): "resource:knowledge_base:view",
    ("POST", "/{kb_id}/terms"): "resource:knowledge_base:edit",
    ("PATCH", "/{kb_id}/terms/{term_id}"): "resource:knowledge_base:edit",
    ("DELETE", "/{kb_id}/terms/{term_id}"): "resource:knowledge_base:edit",
}


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    app = build_guard_app(test_settings)
    try:
        yield app
    finally:
        await app.aclose()


async def test_every_route_carries_the_expected_guard(harness: IamTestApp) -> None:
    guards = route_guards(harness)
    assert set(guards) == set(EXPECTED_GUARDS)
    for route, label in EXPECTED_GUARDS.items():
        assert label in guards[route], route
        resource_guards = {item for item in guards[route] if item.startswith("resource:")}
        expected = {label} if label.startswith("resource:") else set()
        assert resource_guards == expected, route  # 只挂一个资源守卫，不会被别的动作放行


async def test_anonymous_requests_are_401(harness: IamTestApp) -> None:
    anonymous = harness.client()
    for method in ("GET", "POST"):
        response = await anonymous.request(method, RouteCase(method, COLLECTION_PATH, "").url())
        assert response.status_code == HTTPStatus.UNAUTHORIZED
    defaults = await anonymous.get(RouteCase("GET", MODEL_DEFAULTS_PATH, "").url())
    assert defaults.status_code == HTTPStatus.UNAUTHORIZED
    for case in KB_ROUTES:
        response = await anonymous.request(case.method, case.url())
        assert response.status_code == HTTPStatus.UNAUTHORIZED, case


async def test_resource_without_any_action_is_404(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    for case in KB_ROUTES:
        await assert_rejected(actors.stranger, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND")
        # 不存在的库、不是合法 UUID 的 id，对所有者也是 404
        for kb_id in (UNKNOWN_KB_ID, "not-a-uuid"):
            await assert_rejected(
                actors.owner, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", kb_id=kb_id
            )


async def test_missing_action_is_403_and_audited(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    for case in (UPDATE, REINDEX, DELETE):
        await assert_rejected(actors.viewer, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    # 编辑级授权也删不了库：删除只给所有者和 manage_any
    await assert_rejected(actors.editor, DELETE, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    denied = [row for row in harness.audit.detached_rows if row.action == "authz.denied"]
    assert len(denied) == len((UPDATE, REINDEX, DELETE)) + 1
    assert {row.resource_id for row in denied} == {KB_ID}
    assert {row.summary["action"] for row in denied} == {"edit", "delete"}


async def test_manage_any_cannot_read_or_edit(harness: IamTestApp) -> None:
    """详情的基本信息（VIEW）放行，见 PG 路由测试；文档列表、修改、重建都 403。"""
    actors = await seed_actors(harness)
    documents = RouteCase("GET", "/{kb_id}/documents", "view")
    for case in (documents, UPDATE, REINDEX):
        await assert_rejected(actors.manager, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")


async def test_figure_settings_need_the_edit_action(harness: IamTestApp) -> None:
    """图片理解会把图片发给外部模型、产生费用：带完整合法请求体也只有编辑级以上能改。"""
    actors = await seed_actors(harness)
    body = {
        "allow_external_parse": True,
        "figure_mode": "describe",
        "figure_model_or_route": "@vision",
        "figure_max_per_document": 9,
    }
    for who in (actors.viewer, actors.manager):
        response = await who.client.patch(UPDATE.url(), json=body)
        assert response.status_code == HTTPStatus.FORBIDDEN, response.text
        assert response.json()["code"] == "PERMISSION_DENIED"
    stranger = await actors.stranger.client.patch(UPDATE.url(), json=body)
    assert stranger.status_code == HTTPStatus.NOT_FOUND


async def test_create_requires_the_permission_code(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    create = RouteCase("POST", COLLECTION_PATH, "")
    await assert_rejected(actors.owner, create, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    denied = [row for row in harness.audit.detached_rows if row.action == "authz.denied"]
    assert [row.summary.get("permission") for row in denied] == ["knowledge.create"]
