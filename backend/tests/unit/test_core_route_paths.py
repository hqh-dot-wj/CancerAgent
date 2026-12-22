"""嵌套子路由下也要拿到完整的路径模板（FastAPI 0.168 起子路由不再复制进 app.routes）。"""

from __future__ import annotations

import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient

from app.core.route_paths import route_template

pytestmark = pytest.mark.unit


def _app(seen: dict[str, str | None]) -> FastAPI:
    inner = APIRouter(prefix="/usage")

    @inner.get("/summary/{item_id}")
    async def summary(item_id: str, request: Request) -> dict[str, str]:
        seen["template"] = route_template(request.scope)
        return {"id": item_id}

    outer = APIRouter(prefix="/api/admin/v1/model-hub")
    outer.include_router(inner)
    app = FastAPI()
    app.include_router(outer)
    return app


def test_nested_router_gets_full_template_not_concrete_path() -> None:
    seen: dict[str, str | None] = {}
    client = TestClient(_app(seen))
    assert client.get("/api/admin/v1/model-hub/usage/summary/42").status_code == 200
    assert seen["template"] == "/api/admin/v1/model-hub/usage/summary/{item_id}"
    # 第二次走缓存，结果不变
    client.get("/api/admin/v1/model-hub/usage/summary/43")
    assert seen["template"] == "/api/admin/v1/model-hub/usage/summary/{item_id}"


def test_unmatched_scope_has_no_template() -> None:
    assert route_template({"type": "http"}) is None
