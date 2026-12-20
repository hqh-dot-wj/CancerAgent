"""工程化与 M0 基础约束冒烟测试（健康检查、RFC 9457 错误格式、启动配置校验）。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import PROBLEM_MEDIA_TYPE, AppError
from app.main import create_app


@pytest.mark.unit
def test_healthz_returns_ok() -> None:
    app = create_app(validate_settings_on_startup=False)
    with TestClient(app) as client:
        resp = client.get("/healthz")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "agent-platform-backend"


@pytest.mark.unit
def test_app_error_uses_rfc9457_problem_json() -> None:
    app = create_app(validate_settings_on_startup=False)

    @app.get("/_test/forbidden")
    async def _raise_forbidden() -> None:
        raise AppError(
            status_code=403,
            code="FORBIDDEN_RESOURCE",
            title="无权访问目标资源",
            detail="用户不具备该知识库的访问授权",
        )

    with TestClient(app) as client:
        resp = client.get("/_test/forbidden")

    assert resp.status_code == 403
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = resp.json()
    assert body["status"] == 403
    assert body["code"] == "FORBIDDEN_RESOURCE"
    assert body["instance"] == "/_test/forbidden"


@pytest.mark.unit
def test_settings_rejects_missing_or_short_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    for env_key in (
        "DATABASE_URL",
        "REDIS_URL",
        "ENCRYPTION_MASTER_KEY",
        "SESSION_SECRET_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            database_url="postgresql+psycopg://user:pass@localhost:5432/agent",
            redis_url="redis://localhost:6379/0",
            encryption_master_key="too-short",  # type: ignore[arg-type]
            session_secret_key="too-short",  # type: ignore[arg-type]
        )
