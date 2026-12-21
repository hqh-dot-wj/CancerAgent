"""术语接口的守卫（不连数据库）：列表要 view，增删要 edit；没有任何动作 404，缺动作 403。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest

from app.core.config import Settings
from tests.helpers.iam_app import IamTestApp
from tests.helpers.knowledge_bases_guards import (
    UNKNOWN_KB_ID,
    RouteCase,
    assert_rejected,
    build_guard_app,
    seed_actors,
)

pytestmark = pytest.mark.security

LIST = RouteCase("GET", "/{kb_id}/terms", "view")
ADD = RouteCase("POST", "/{kb_id}/terms", "edit")
UPDATE = RouteCase("PATCH", "/{kb_id}/terms/{term_id}", "edit")
REMOVE = RouteCase("DELETE", "/{kb_id}/terms/{term_id}", "edit")


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    app = build_guard_app(test_settings)
    try:
        yield app
    finally:
        await app.aclose()


async def test_term_routes_reject_by_level(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    anonymous = harness.client()
    for case in (LIST, ADD, UPDATE, REMOVE):
        response = await anonymous.request(case.method, case.url())
        assert response.status_code == HTTPStatus.UNAUTHORIZED, case
        await assert_rejected(actors.stranger, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND")
        await assert_rejected(
            actors.owner, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", kb_id=UNKNOWN_KB_ID
        )
        await assert_rejected(actors.manager, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    for case in (ADD, UPDATE, REMOVE):
        await assert_rejected(actors.viewer, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
