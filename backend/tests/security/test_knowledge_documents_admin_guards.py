"""文档管理新接口和知识库读数的守卫（knowledge-admin-v2.md 第 3.1–3.3 节，不连数据库）。

批量要 edit；下载、分块、标签统计、本库花费要 view。没有任何动作 404，缺动作 403 并记审计；
只有 knowledge.manage_any 的人（能管不能看）都做不了。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest
from fastapi import APIRouter, FastAPI

from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.knowledge.api import documents_admin, stats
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

DOCUMENT = "/{kb_id}/documents/{document_id}"
READS = (
    RouteCase("GET", f"{DOCUMENT}/download", "view"),
    RouteCase("GET", f"{DOCUMENT}/chunks", "view"),
    RouteCase("GET", "/{kb_id}/document-tags", "view"),
    RouteCase("GET", "/{kb_id}/usage", "view"),
)
WRITES = (RouteCase("POST", "/{kb_id}/documents/batch", "edit"),)
EXPECTED_GUARDS = {
    (case.method, case.template): f"resource:knowledge_base:{case.action}"
    for case in (*READS, *WRITES)
}


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    router = APIRouter()
    for module in (stats, documents_admin):
        router.include_router(module.router, prefix=KNOWLEDGE_API_PREFIX)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    harness = attach_iam_test_state(app, settings=test_settings)
    try:
        yield harness
    finally:
        await harness.aclose()


async def test_every_route_carries_one_resource_guard(harness: IamTestApp) -> None:
    guards = route_guards(harness)
    assert set(guards) == set(EXPECTED_GUARDS)
    for route, label in EXPECTED_GUARDS.items():
        assert {item for item in guards[route] if item.startswith("resource:")} == {label}, route


async def test_anonymous_requests_are_401(harness: IamTestApp) -> None:
    anonymous = harness.client()
    for case in (*READS, *WRITES):
        response = await anonymous.request(case.method, case.url())
        assert response.status_code == HTTPStatus.UNAUTHORIZED, case


async def test_inaccessible_kb_is_404(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    for case in (*READS, *WRITES):
        await assert_rejected(actors.stranger, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND")
        await assert_rejected(
            actors.owner, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", kb_id=UNKNOWN_KB_ID
        )


async def test_viewer_cannot_batch(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    for case in WRITES:
        await assert_rejected(actors.viewer, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    denied = [row for row in harness.audit.detached_rows if row.action == "authz.denied"]
    assert {(row.resource_id, row.summary["action"]) for row in denied} == {(KB_ID, "edit")}


async def test_manage_any_cannot_read_or_batch(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    for case in (*READS, *WRITES):
        await assert_rejected(actors.manager, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
