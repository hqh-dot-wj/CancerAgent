"""文档接口的守卫（不连数据库）：读要 view、写要 edit；没有任何动作 404，缺动作 403 并记审计。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest

from app.core.config import Settings
from tests.helpers.iam_app import IamTestApp
from tests.helpers.knowledge_bases_guards import (
    KB_ID,
    UNKNOWN_KB_ID,
    RouteCase,
    assert_rejected,
    build_guard_app,
    seed_actors,
)

pytestmark = pytest.mark.security

DOCUMENT = "/{kb_id}/documents/{document_id}"
READS = (
    RouteCase("GET", "/{kb_id}/documents", "view"),
    RouteCase("GET", DOCUMENT, "view"),
    RouteCase("GET", f"{DOCUMENT}/paragraphs", "view"),
)
WRITES = (
    RouteCase("POST", "/{kb_id}/documents/uploads", "edit"),
    RouteCase("POST", f"{DOCUMENT}/complete", "edit"),
    RouteCase("POST", f"{DOCUMENT}/retry", "edit"),
    RouteCase("POST", f"{DOCUMENT}/reindex", "edit"),
    RouteCase("POST", f"{DOCUMENT}/enable", "edit"),
    RouteCase("POST", f"{DOCUMENT}/disable", "edit"),
    RouteCase("DELETE", DOCUMENT, "edit"),
)


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    app = build_guard_app(test_settings)
    try:
        yield app
    finally:
        await app.aclose()


async def test_anonymous_requests_are_401(harness: IamTestApp) -> None:
    anonymous = harness.client()
    for case in (*READS, *WRITES):
        response = await anonymous.request(case.method, case.url())
        assert response.status_code == HTTPStatus.UNAUTHORIZED, case


async def test_documents_of_inaccessible_kb_are_404(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    for case in (*READS, *WRITES):
        await assert_rejected(actors.stranger, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND")
        await assert_rejected(
            actors.owner, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", kb_id=UNKNOWN_KB_ID
        )


async def test_viewer_cannot_write(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    for case in WRITES:
        await assert_rejected(actors.viewer, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    denied = [row for row in harness.audit.detached_rows if row.action == "authz.denied"]
    assert len(denied) == len(WRITES)
    assert {(row.resource_id, row.summary["action"]) for row in denied} == {(KB_ID, "edit")}


async def test_manage_any_sees_no_document(harness: IamTestApp) -> None:
    """能管不能看：管理员不能列文档、看段落，也不能上传或改文档。"""
    actors = await seed_actors(harness)
    for case in (*READS, *WRITES):
        await assert_rejected(actors.manager, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
