"""段落在线治理与关联问题接口的守卫测试（不连数据库）：读要 view，写要 edit。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest
from fastapi import FastAPI

from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.knowledge.router import router as knowledge_router
from tests.helpers.iam_app import IamTestApp, attach_iam_test_state
from tests.helpers.knowledge_bases_guards import (
    UNKNOWN_KB_ID,
    RouteCase,
    assert_rejected,
    seed_actors,
)

pytestmark = pytest.mark.security

BASE = "/{kb_id}/documents/00000000-0000-0000-0000-000000000001/paragraphs"
PARA = f"{BASE}/00000000-0000-0000-0000-000000000002"

GET_PARAGRAPH = RouteCase("GET", PARA, "view")
LIST_QUESTIONS = RouteCase("GET", f"{PARA}/questions", "view")
WRITE_CASES = (
    RouteCase("POST", BASE, "edit"),
    RouteCase("PATCH", PARA, "edit"),
    RouteCase("DELETE", PARA, "edit"),
    RouteCase("POST", f"{PARA}/questions", "edit"),
    RouteCase("POST", f"{PARA}/questions/generate", "edit"),
    RouteCase("DELETE", f"{PARA}/questions/00000000-0000-0000-0000-000000000003", "edit"),
)


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(knowledge_router)
    iam_app = attach_iam_test_state(app, settings=test_settings)
    try:
        yield iam_app
    finally:
        await iam_app.aclose()


async def test_paragraph_routes_reject_by_level(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    anonymous = harness.client()
    for case in (GET_PARAGRAPH, LIST_QUESTIONS, *WRITE_CASES):
        response = await anonymous.request(case.method, case.url())
        assert response.status_code == HTTPStatus.UNAUTHORIZED, case
        await assert_rejected(actors.stranger, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND")
        await assert_rejected(
            actors.owner, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", kb_id=UNKNOWN_KB_ID
        )
        await assert_rejected(actors.manager, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    for case in WRITE_CASES:
        await assert_rejected(actors.viewer, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
