"""store-api 探针、配置强校验与 RFC 9457 错误底座测试。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import StoreSettings
from app.errors import PROBLEM_MEDIA_TYPE, StoreError
from app.main import create_app


def test_store_probes_and_degraded_readyz() -> None:
    async def ok_db() -> dict[str, str]:
        return {"status": "ok"}

    async def broken_db() -> dict[str, str]:
        raise RuntimeError("db down")

    app = create_app(validate_settings_on_startup=False, readiness_checks={"postgres": ok_db})

    @app.get("/store/api/v1/_test/revoked")
    async def _revoked() -> None:
        raise StoreError(status_code=410, code="PACKAGE_REVOKED", title="该包版本已被吊销")

    with TestClient(app) as client:
        for path in ("/store/api/v1/livez", "/store/api/v1/healthz", "/store/api/v1/readyz"):
            resp = client.get(path, headers={"X-Request-ID": "store-req-1"})
            assert resp.status_code == 200
            assert resp.headers["x-request-id"] == "store-req-1"
            assert resp.json()["service"] == "agent-platform-store-api"

        err = client.get("/store/api/v1/_test/revoked")
        assert err.status_code == 410
        assert err.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        assert err.json()["code"] == "PACKAGE_REVOKED"

    degraded = create_app(
        validate_settings_on_startup=False,
        readiness_checks={"postgres": broken_db},
    )
    with TestClient(degraded) as client:
        resp = client.get("/store/api/v1/readyz")
        assert resp.status_code == 503
        assert resp.json()["status"] == "not_ready"


def test_store_settings_rejects_short_secret() -> None:
    with pytest.raises(ValidationError):
        StoreSettings(
            _env_file=None,  # type: ignore[call-arg]
            database_url="postgresql+psycopg://store:p@localhost:5432/store",
            session_secret_key="too-short",  # type: ignore[arg-type]
        )
