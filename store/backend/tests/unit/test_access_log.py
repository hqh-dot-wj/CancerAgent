"""访问日志和出错日志里没有一次性链接的令牌；没处理的异常也查得到是哪个请求（app/middleware.py）。"""

from __future__ import annotations

import json
import logging
from io import StringIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import register_error_handlers
from app.middleware import JsonFormatter, RequestContextMiddleware, loggable_path

pytestmark = [pytest.mark.unit, pytest.mark.security]
TOKEN = "test-token-value-01"
API = "/store/api/v1"


@pytest.mark.parametrize(
    ("path", "logged"),
    [
        (f"{API}/account-links/{TOKEN}", f"{API}/account-links/***"),
        (f"{API}/account-links/{TOKEN}/accept", f"{API}/account-links/***/accept"),
        (f"{API}/invitations/{TOKEN}/accept", f"{API}/invitations/***/accept"),
    ],
)
def test_link_tokens_are_masked(path: str, logged: str) -> None:
    assert loggable_path(path) == logged


@pytest.mark.parametrize("path", ["/reviews", "/publishers/example/invitations/inv_1"])
def test_other_paths_stay_readable(path: str) -> None:
    assert loggable_path(API + path) == API + path


def _failing_app() -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(RequestContextMiddleware)

    @app.get(API + "/account-links/{token}")
    async def fail(token: str) -> None:
        raise RuntimeError("测试")

    return app


def test_a_500_can_be_traced_back_to_its_request() -> None:
    """响应和日志里都有请求 ID，用户报了问题才查得到。"""
    output = StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("app.errors")
    logger.addHandler(handler)
    try:
        with TestClient(_failing_app(), raise_server_exceptions=False) as client:
            for request_id in ("req-1", "req-2"):
                headers = {"X-Request-ID": request_id}
                response = client.get(f"{API}/account-links/{TOKEN}", headers=headers)
                assert response.status_code == 500
                assert response.json()["request_id"] == request_id
                assert response.headers["x-request-id"] == request_id
                assert response.headers["x-content-type-options"] == "nosniff"
    finally:
        logger.removeHandler(handler)
    logged = [json.loads(line)["request_id"] for line in output.getvalue().splitlines()]
    assert logged == ["req-1", "req-2"]


def test_a_failing_link_request_leaves_no_token_in_the_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = _failing_app()
    with caplog.at_level(logging.INFO), TestClient(app, raise_server_exceptions=False) as client:
        assert client.get(f"{API}/account-links/{TOKEN}").status_code == 500
    ours = [
        record.getMessage() for record in caplog.records if record.name.startswith(("store", "app"))
    ]
    assert len(ours) == 2
    assert all(TOKEN not in line and "/account-links/***" in line for line in ours)
