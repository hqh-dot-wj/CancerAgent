"""模型中心 v2 管理接口的守卫（docs/design/model-hub-v2.md 第 6.1 节）。

写接口、供应商详情、引用列表、测试都要 model.manage；模型、路由详情只要 model.read。
没有权限时 403，门面不会被调用，并记一条 authz.denied。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import NoReturn

import httpx
import pytest
from fastapi.routing import APIRoute, iter_route_contexts

from app.core.config import Settings
from app.core.errors import AppError
from app.main import create_app
from app.model_hub.router import get_model_hub_service
from tests.helpers.iam_app import IamTestApp, attach_iam_test_state

pytestmark = pytest.mark.security

PREFIX = "/api/admin/v1/model-hub"
STUB_CODE = "STUB_REACHED"
PROVIDER = "/providers/prv_x"
CREDENTIAL = f"{PROVIDER}/credentials/cred_x"
ENDPOINT = f"{PROVIDER}/endpoints/ep_x"
MODEL = "/models/mdl_x"
ROUTE = "/routes/mrt_x"

# (方法, 路径, 请求体)：全部要 model.manage
MANAGE_ROUTES: list[tuple[str, str, dict[str, str] | None]] = [
    ("GET", PROVIDER, None),
    ("PATCH", PROVIDER, {}),
    ("POST", f"{PROVIDER}/disable", None),
    ("POST", f"{PROVIDER}/enable", None),
    ("DELETE", PROVIDER, None),
    ("GET", f"{PROVIDER}/references", None),
    ("PATCH", CREDENTIAL, {}),
    ("POST", f"{CREDENTIAL}/disable", None),
    ("POST", f"{CREDENTIAL}/enable", None),
    ("POST", f"{CREDENTIAL}/rotate", {"api_key": "sk-rotated"}),
    ("POST", f"{CREDENTIAL}/test?model_id=mdl_x", None),
    ("DELETE", CREDENTIAL, None),
    ("PATCH", ENDPOINT, {}),
    ("POST", f"{ENDPOINT}/disable", None),
    ("POST", f"{ENDPOINT}/enable", None),
    ("POST", f"{ENDPOINT}/check", None),
    ("DELETE", ENDPOINT, None),
    ("PATCH", MODEL, {}),
    ("POST", f"{MODEL}/disable", None),
    ("POST", f"{MODEL}/enable", None),
    ("DELETE", MODEL, None),
    ("GET", f"{MODEL}/references", None),
    ("POST", f"{MODEL}/test", None),
    ("PATCH", ROUTE, {}),
    ("POST", f"{ROUTE}/disable", None),
    ("POST", f"{ROUTE}/enable", None),
    ("DELETE", ROUTE, None),
    ("GET", f"{ROUTE}/references", None),
    ("POST", f"{ROUTE}/test", None),
    ("GET", "/embedding-spaces/7/references", None),
]
READ_ROUTES = [("GET", MODEL, None), ("GET", ROUTE, None)]
# v1 的新建接口也带路径参数，不在这一轮的清单里
V1_ROUTES = {
    ("POST", f"{PREFIX}/providers/{{provider_id}}/credentials"),
    ("POST", f"{PREFIX}/providers/{{provider_id}}/endpoints"),
}


def _stub_reached(*_args: object, **_kwargs: object) -> NoReturn:
    raise AppError(status_code=HTTPStatus.CONFLICT, code=STUB_CODE, title="门面被调用")


class _StubFacade:
    """任何方法都抛 STUB_REACHED：响应是它说明请求通过了守卫。"""

    def __getattr__(self, name: str) -> object:
        async def _call(*args: object, **kwargs: object) -> NoReturn:
            _stub_reached(name, *args, **kwargs)

        return _call


class _StubService(_StubFacade):
    management = _StubFacade()


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    app = create_app(validate_settings_on_startup=False)
    app.dependency_overrides[get_model_hub_service] = _StubService
    iam = attach_iam_test_state(app, settings=test_settings)
    try:
        yield iam
    finally:
        await iam.aclose()


async def _send(
    client: httpx.AsyncClient, method: str, path: str, body: dict[str, str] | None
) -> httpx.Response:
    return await client.request(method, f"{PREFIX}{path}", json=body)


def test_listed_routes_cover_every_v2_management_route() -> None:
    """清单和应用里实际挂的管理接口一致：新接口漏写在这里会失败。"""
    app = create_app(validate_settings_on_startup=False)
    mounted = {
        (method, ctx.path)
        for ctx in iter_route_contexts(app.routes)
        if isinstance(ctx.original_route, APIRoute) and ctx.path.startswith(PREFIX)
        for method in ctx.methods
        if "{" in ctx.path and "/usage" not in ctx.path
    }
    listed = {(m, p) for m, p, _ in [*MANAGE_ROUTES, *READ_ROUTES]}

    def _template(path: str) -> str:
        return (
            path.split("?")[0]
            .replace("prv_x", "{provider_id}")
            .replace("cred_x", "{credential_id}")
            .replace("ep_x", "{endpoint_id}")
            .replace("mdl_x", "{model_id}")
            .replace("mrt_x", "{route_id}")
            .replace("/7/", "/{space_id}/")
        )

    assert {(m, f"{PREFIX}{_template(p)}") for m, p in listed} == mounted - V1_ROUTES


async def test_reader_is_denied_on_manage_routes(harness: IamTestApp) -> None:
    reader = await harness.login_as("reader", permissions={"model.read"})
    for method, path, body in MANAGE_ROUTES:
        resp = await _send(reader.client, method, path, body)
        assert resp.status_code == HTTPStatus.FORBIDDEN, (method, path, resp.text)
    denied = [row for row in harness.audit.detached_rows if row.action == "authz.denied"]
    assert len(denied) == len(MANAGE_ROUTES)
    assert {row.summary["permission"] for row in denied} == {"model.manage"}


async def test_reader_reaches_detail_routes(harness: IamTestApp) -> None:
    reader = await harness.login_as("reader", permissions={"model.read"})
    for method, path, body in READ_ROUTES:
        resp = await _send(reader.client, method, path, body)
        assert resp.json()["code"] == STUB_CODE, (method, path)


async def test_anyone_without_model_permissions_is_denied(harness: IamTestApp) -> None:
    outsider = await harness.login_as("outsider", permissions={"iam.user.read"})
    for method, path, body in [*MANAGE_ROUTES, *READ_ROUTES]:
        resp = await _send(outsider.client, method, path, body)
        assert resp.status_code == HTTPStatus.FORBIDDEN, (method, path)


async def test_manager_passes_every_guard(harness: IamTestApp) -> None:
    manager = await harness.login_as("manager", permissions={"model.read", "model.manage"})
    for method, path, body in [*MANAGE_ROUTES, *READ_ROUTES]:
        resp = await _send(manager.client, method, path, body)
        assert resp.json()["code"] == STUB_CODE, (method, path, resp.text)
