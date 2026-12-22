"""命中测试与评测接口的守卫（不连数据库）：命中测试、用例与评测作业的查询要 view，
增删改和提交评测要 edit。

命中测试会读出段落正文：只有 knowledge.manage_any 的人（能管不能看）也做不了。
过了守卫的请求会碰到占位的数据库会话，所以这里只测拒绝；放行之后的行为见 tests/integration。
模型中心换成替身：命中测试的模型自选检查在路由函数里，依赖要先能装配起来。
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
from app.knowledge.api import eval as eval_api
from app.knowledge.api import missed as missed_api
from app.knowledge.api import retrieval as retrieval_api
from app.knowledge.deps import get_model_hub_port
from app.knowledge.router import KNOWLEDGE_API_PREFIX
from app.knowledge.schemas.common import RetrievalOptions
from tests.helpers.iam_app import IamTestApp, LoggedIn, attach_iam_test_state
from tests.helpers.knowledge_bases_guards import KB_ID, UNKNOWN_KB_ID, route_guards, seed_actors
from tests.helpers.knowledge_fakes import FakeModelHub

pytestmark = pytest.mark.security

CASE_ID = str(uuid.uuid4())
RUN_ID = str(uuid.uuid4())
ITEM_ID = str(uuid.uuid4())


@dataclass(frozen=True)
class RouteCase:
    method: str
    template: str
    action: str

    def url(self, kb_id: str = KB_ID) -> str:
        path = self.template.format(kb_id=kb_id, case_id=CASE_ID, run_id=RUN_ID, item_id=ITEM_ID)
        return KNOWLEDGE_API_PREFIX + path


HIT_TEST = RouteCase("POST", "/{kb_id}/hit-test", "view")
LIST_CASES = RouteCase("GET", "/{kb_id}/eval-cases", "view")
CREATE_CASE = RouteCase("POST", "/{kb_id}/eval-cases", "edit")
BATCH_CASES = RouteCase("POST", "/{kb_id}/eval-cases/batch", "edit")
SYNTH_CASES = RouteCase("POST", "/{kb_id}/eval-cases/synthesize", "edit")
UPDATE_CASE = RouteCase("PUT", "/{kb_id}/eval-cases/{case_id}", "edit")
DELETE_CASE = RouteCase("DELETE", "/{kb_id}/eval-cases/{case_id}", "edit")
RUN_EVAL = RouteCase("POST", "/{kb_id}/eval-runs", "edit")
LIST_RUNS = RouteCase("GET", "/{kb_id}/eval-runs", "view")
GET_RUN = RouteCase("GET", "/{kb_id}/eval-runs/{run_id}", "view")
LIST_MISSED = RouteCase("GET", "/{kb_id}/missed-queries", "view")
RECORD_MISSED = RouteCase("POST", "/{kb_id}/missed-queries", "edit")
UPDATE_MISSED = RouteCase("PATCH", "/{kb_id}/missed-queries/{item_id}", "edit")
DELETE_MISSED = RouteCase("DELETE", "/{kb_id}/missed-queries/{item_id}", "edit")
ALL = (
    HIT_TEST,
    LIST_CASES,
    CREATE_CASE,
    BATCH_CASES,
    SYNTH_CASES,
    UPDATE_CASE,
    DELETE_CASE,
    RUN_EVAL,
    LIST_RUNS,
    GET_RUN,
    LIST_MISSED,
    RECORD_MISSED,
    UPDATE_MISSED,
    DELETE_MISSED,
)
EDIT_ONLY = tuple(case for case in ALL if case.action == "edit")


def _fake_model_hub() -> FakeModelHub:
    return FakeModelHub()


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    router = APIRouter()
    for module in (retrieval_api, eval_api, missed_api):
        router.include_router(module.router, prefix=KNOWLEDGE_API_PREFIX)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_model_hub_port] = _fake_model_hub
    built = attach_iam_test_state(app, settings=test_settings)
    try:
        yield built
    finally:
        await built.aclose()


async def assert_rejected(
    who: LoggedIn, case: RouteCase, status: HTTPStatus, code: str, *, kb_id: str = KB_ID
) -> None:
    """不带请求体：守卫在解析请求体之前执行，拒绝的结果和请求体无关。"""
    response = await who.client.request(case.method, case.url(kb_id))
    assert response.status_code == status, (case, response.text)
    assert response.json()["code"] == code, case


def test_every_route_has_its_resource_guard(harness: IamTestApp) -> None:
    guards = route_guards(harness)
    for case in ALL:
        labels = guards[(case.method, case.template)]
        assert f"resource:knowledge_base:{case.action}" in labels, case


async def test_routes_reject_by_level(harness: IamTestApp) -> None:
    actors = await seed_actors(harness)
    anonymous = harness.client()
    for case in ALL:
        response = await anonymous.request(case.method, case.url())
        assert response.status_code == HTTPStatus.UNAUTHORIZED, case
        await assert_rejected(actors.stranger, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND")
        await assert_rejected(
            actors.owner, case, HTTPStatus.NOT_FOUND, "RESOURCE_NOT_FOUND", kb_id=UNKNOWN_KB_ID
        )
    for case in EDIT_ONLY:
        await assert_rejected(actors.viewer, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")


async def test_manage_any_alone_cannot_read_content(harness: IamTestApp) -> None:
    """能管不能看：命中测试、用例列表、评测报告都会读出段落，manage_any 只有授权、转交、删除。"""
    actors = await seed_actors(harness)
    for case in ALL:
        await assert_rejected(actors.manager, case, HTTPStatus.FORBIDDEN, "PERMISSION_DENIED")


@pytest.mark.parametrize("field", ["rerank_model_or_route", "query_model_or_route"])
async def test_viewer_cannot_pick_hit_test_models(harness: IamTestApp, field: str) -> None:
    """只有 view 时只能用知识库设置里的模型：自选改写、重排模型 403，并记一条拒绝。"""
    actors = await seed_actors(harness)
    body = {"query": "报销流程", "options": {field: "my-model"}}
    response = await actors.viewer.client.post(HIT_TEST.url(), json=body)
    assert response.status_code == HTTPStatus.FORBIDDEN, response.text
    assert response.json()["code"] == "HIT_TEST_MODEL_OVERRIDE_FORBIDDEN"
    [denied] = [row for row in harness.audit.detached_rows if row.action == "authz.denied"]
    assert denied.error_code == "HIT_TEST_MODEL_OVERRIDE_FORBIDDEN"
    assert (denied.resource_type, denied.resource_id) == ("knowledge_base", KB_ID)
    assert denied.summary["fields"] == [field]


def test_switches_alone_are_not_model_overrides() -> None:
    """只开关改写、重排、调数值参数不算自选模型：只有 view 的人也能用库上配的模型。

    放行之后用库上改写模型的行为见 tests/integration/test_knowledge_retrieval_api_pg.py。
    """
    switches = RetrievalOptions(rewrite_query=True, rerank=False, top_n=3)
    assert retrieval_api._model_overrides(switches) == []
    assert retrieval_api._model_overrides(None) == []
    both = RetrievalOptions(rerank_model_or_route="@r", query_model_or_route="@q")
    assert retrieval_api._model_overrides(both) == ["rerank_model_or_route", "query_model_or_route"]
