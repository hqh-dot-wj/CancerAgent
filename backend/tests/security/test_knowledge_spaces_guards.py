"""换模型接口的守卫（不连数据库）：读要 view、写要 edit；没有任何动作 404，缺动作 403 并记拒绝审计。

过了守卫的请求会碰到占位的数据库会话，所以这里只测拒绝；放行之后的行为（含迁移 id 不能跨库）
由 tests/integration/test_knowledge_spaces_api_pg.py 覆盖。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from http import HTTPStatus

import pytest
from fastapi import APIRouter, FastAPI

from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.knowledge.api import spaces
from app.knowledge.router import KNOWLEDGE_API_PREFIX
from tests.helpers.iam_app import IamTestApp, LoggedIn, attach_iam_test_state
from tests.helpers.knowledge_bases_guards import KB_ID, UNKNOWN_KB_ID, route_guards, seed_actors

pytestmark = pytest.mark.security

MIGRATION_ID = str(uuid.uuid4())
COLLECTION = "/{kb_id}/space-migrations"
ITEM = COLLECTION + "/{migration_id}"


@dataclass(frozen=True)
class Case:
    method: str
    template: str
    action: str

    def url(self, kb_id: str = KB_ID) -> str:
        return KNOWLEDGE_API_PREFIX + self.template.format(kb_id=kb_id, migration_id=MIGRATION_ID)


READS = (Case("GET", COLLECTION, "view"), Case("GET", ITEM, "view"))
WRITES = (
    Case("POST", COLLECTION, "edit"),
    *(Case("POST", f"{ITEM}/{verb}", "edit") for verb in ("switch", "rollback", "retire")),
    *(Case("POST", f"{ITEM}/{verb}", "edit") for verb in ("cancel", "retry")),
)
ALL = (*READS, *WRITES)


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    app = FastAPI()
    register_error_handlers(app)
    router = APIRouter()
    router.include_router(spaces.router, prefix=KNOWLEDGE_API_PREFIX)
    app.include_router(router)
    built = attach_iam_test_state(app, settings=test_settings)
    try:
        yield built
    finally:
        await built.aclose()


async def assert_rejected(
    who: LoggedIn, case: Case, status: HTTPStatus, code: str, *, kb_id: str = KB_ID
) -> None:
    """不带请求体：守卫排在请求体校验之前，拒绝的结果和请求体无关。"""
    response = await who.client.request(case.method, case.url(kb_id))
    assert response.status_code == status, (case, response.text)
    assert response.json()["code"] == code, case


def test_every_route_has_exactly_its_resource_guard(harness: IamTestApp) -> None:
    """写接口另有取登录人的依赖（标签 authenticated），这里只比资源守卫。"""
    expected = {
        (case.method, case.template): {f"resource:knowledge_base:{case.action}"} for case in ALL
    }
    found = {
        route: {label for label in labels if label.startswith("resource:")}
        for route, labels in route_guards(harness).items()
    }
    assert found == expected


async def test_anonymous_requests_are_401(harness: IamTestApp) -> None:
    anonymous = harness.client()
    for case in ALL:
        response = await anonymous.request(case.method, case.url())
        assert response.status_code == HTTPStatus.UNAUTHORIZED, case


async def test_invisible_knowledge_base_is_404(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    for case in ALL:
        await assert_rejected(actors.stranger, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND")
        await assert_rejected(
            actors.owner, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", kb_id=UNKNOWN_KB_ID
        )
        await assert_rejected(
            actors.owner, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", kb_id="not-a-uuid"
        )


async def test_manage_any_cannot_view_or_operate(harness: IamTestApp) -> None:
    """knowledge.manage_any 只管删除、授权、转让：看不了迁移，也换不了模型。"""
    actors = await seed_actors(harness)
    for case in ALL:
        await assert_rejected(actors.manager, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")


async def test_viewer_cannot_operate_and_denial_is_audited(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    for case in WRITES:
        await assert_rejected(actors.viewer, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")
    denied = [row for row in harness.audit.detached_rows if row.outcome == "denied"]
    assert denied
    assert {row.actor_id for row in denied} >= {actors.viewer.user.id}
    assert {row.resource_id for row in denied} == {KB_ID}
