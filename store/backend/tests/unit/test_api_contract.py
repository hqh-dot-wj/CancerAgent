"""接口契约：全部业务接口都登记了错误格式，改状态的都要请求头；和导出的 OpenAPI 一致。"""

from __future__ import annotations

import httpx
import pytest

from app.api import API_PREFIX
from app.main import create_app
from scripts.export_openapi import DEFAULT_OUTPUT, render_openapi

pytestmark = pytest.mark.unit
OPEN_PATHS = {f"{API_PREFIX}/livez", f"{API_PREFIX}/healthz", f"{API_PREFIX}/readyz"}


def test_exported_openapi_is_current() -> None:
    assert DEFAULT_OUTPUT.read_text("utf-8") == render_openapi()


def test_every_operation_declares_problem_response() -> None:
    paths = create_app(validate_settings_on_startup=False).openapi()["paths"]
    missing = [
        f"{method} {path}"
        for path, operations in paths.items()
        if path not in OPEN_PATHS
        for method, operation in operations.items()
        if "default" not in operation["responses"]
    ]
    assert missing == []


async def test_writes_need_client_header() -> None:
    app = create_app(validate_settings_on_startup=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://store.test") as client:
        response = await client.post(f"{API_PREFIX}/auth/login", json={})
    assert response.status_code == 403
    assert response.json()["code"] == "CLIENT_HEADER_REQUIRED"
