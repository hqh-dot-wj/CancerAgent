"""多源导入接口的守卫（不连数据库）：FAQ 导入、网页导入、网页刷新都要 edit。

逐级：未登录 401；看不到这个库 404；只有 view、只有 knowledge.manage_any 都 403，并记拒绝审计。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest
from fastapi import FastAPI

from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.knowledge.api import sources as sources_api
from app.knowledge.router import KNOWLEDGE_API_PREFIX
from tests.helpers.iam_app import IamTestApp, attach_iam_test_state
from tests.helpers.knowledge_bases_guards import (
    KB_ID,
    UNKNOWN_KB_ID,
    RouteCase,
    assert_rejected,
    route_guards,
    seed_actors,
)

pytestmark = pytest.mark.security

CASES = (
    RouteCase("POST", "/{kb_id}/documents/faq", "edit"),
    RouteCase("POST", "/{kb_id}/documents/web", "edit"),
    RouteCase("POST", "/{kb_id}/documents/{document_id}/refresh", "edit"),
)


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(sources_api.router, prefix=KNOWLEDGE_API_PREFIX)
    built = attach_iam_test_state(app, settings=test_settings)
    try:
        yield built
    finally:
        await built.aclose()


def test_every_route_requires_edit(harness: IamTestApp) -> None:
    guards = route_guards(harness)
    for case in CASES:
        assert "resource:knowledge_base:edit" in guards[(case.method, case.template)], case


async def test_routes_reject_level_by_level(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    anonymous = harness.client()
    for case in CASES:
        response = await anonymous.request(case.method, case.url())
        assert response.status_code == HTTPStatus.UNAUTHORIZED, case
        await assert_rejected(actors.stranger, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND")
        await assert_rejected(
            actors.owner, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", kb_id=UNKNOWN_KB_ID
        )
        await assert_rejected(actors.viewer, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
        await assert_rejected(actors.manager, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")


async def test_viewer_denials_are_audited(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    for case in CASES:
        await assert_rejected(actors.viewer, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    denied = [row for row in harness.audit.detached_rows if row.action == "authz.denied"]
    assert len(denied) == len(CASES)
    assert {(row.resource_id, row.summary["action"]) for row in denied} == {(KB_ID, "edit")}
