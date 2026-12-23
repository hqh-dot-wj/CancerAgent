"""store-api 探针、配置强校验与 RFC 9457 错误底座测试。"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import StoreSettings
from app.errors import PROBLEM_MEDIA_TYPE, StoreError
from app.main import create_app
from app.storage import S3PackageStorage
from tests.conftest import make_settings


def test_store_probes_and_degraded_readyz() -> None:
    async def ok_db() -> dict[str, str]:
        return {"status": "ok"}

    async def broken_db() -> dict[str, str]:
        raise RuntimeError("connection to server at db.internal.test failed")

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
        # 不用登录就能看，不带异常的文本：里面有主机名、端口
        assert resp.json()["checks"] == {"postgres": {"status": "error"}}
        assert resp.json()["status"] == "not_ready"


async def test_storage_health_only_needs_the_private_bucket() -> None:
    """store-api 没有公开桶的权限（docs/design/store-v1.md 4.1），查它就永远不会就绪。"""
    settings = make_settings()
    storage = S3PackageStorage(settings)
    storage._client = MagicMock()
    assert await storage.check_health() == {"status": "ok"}
    storage._client.head_bucket.assert_called_once_with(Bucket=settings.s3_private_bucket)


def test_framework_errors_are_problem_json() -> None:
    """没有这个路径、方法不对：框架自己抛的也是 problem+json，Allow 头照样带着。"""
    app = create_app(validate_settings_on_startup=False)
    with TestClient(app) as client:
        missing = client.get("/store/api/v1/no-such-path")
        assert missing.status_code == 404
        assert missing.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        assert (missing.json()["code"], missing.json()["title"]) == ("HTTP_404", "没有这个接口")
        method = client.delete("/store/api/v1/livez", headers={"X-Store-Client": "web"})
        assert method.status_code == 405, method.text
        assert method.headers["allow"] == "GET"
        assert (method.json()["code"], method.json()["title"]) == ("HTTP_405", "接口不支持这个方法")


def test_store_settings_rejects_short_secret() -> None:
    with pytest.raises(ValidationError):
        StoreSettings(
            _env_file=None,  # type: ignore[call-arg]
            database_url="postgresql+psycopg://store:p@localhost:5432/store",
            session_secret_key="too-short",  # type: ignore[arg-type]
        )
