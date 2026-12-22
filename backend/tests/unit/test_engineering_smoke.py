"""工程化与 M0 基础约束冒烟测试（健康检查、RFC 9457 错误格式与扩展成员、启动配置校验）。"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import (
    PROBLEM_MEDIA_TYPE,
    RESERVED_PROBLEM_MEMBERS,
    AppError,
    register_error_handlers,
)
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
    assert "issues" not in body


def _raising_app(exc: AppError) -> FastAPI:
    """只装错误处理器的应用：扩展成员的测试不依赖 create_app 的装配。"""
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/_test/problem")
    async def _raise() -> None:
        raise exc

    return app


@pytest.mark.unit
def test_app_error_extensions_merge_into_problem_body() -> None:
    issues = [{"code": "START_MISSING", "level": "error", "node_id": None, "params": {}}]
    run_id = uuid.uuid4()
    exc = AppError(
        status_code=400,
        code="GRAPH_INVALID",
        title="图里有问题",
        extensions={"issues": issues, "run_id": run_id},
    )

    with TestClient(_raising_app(exc)) as client:
        resp = client.get("/_test/problem")

    assert resp.status_code == 400
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = resp.json()
    assert body["code"] == "GRAPH_INVALID"
    assert body["issues"] == issues
    # 不是 JSON 原生类型的值按 jsonable_encoder 转换，不会让错误响应本身变成 500
    assert body["run_id"] == str(run_id)


@pytest.mark.unit
def test_app_error_extensions_cannot_override_standard_members() -> None:
    references = [{"agent_id": "0193", "agent_name": "售前助手", "version": 3}]
    source = {name: "forged" for name in RESERVED_PROBLEM_MEMBERS} | {"references": references}
    exc = AppError(status_code=409, code="TOOL_IN_USE", title="工具还在被使用", extensions=source)
    source["late"] = True

    with TestClient(_raising_app(exc)) as client:
        resp = client.get("/_test/problem", headers={"X-Request-ID": "req-ext-1"})

    standard = {"type", "title", "status", "detail", "instance", "code", "request_id"}
    assert standard == RESERVED_PROBLEM_MEMBERS
    # detail 为空时不出现在响应里，扩展成员也补不上；构造之后再改原字典不影响异常
    assert resp.json() == {
        "type": "about:blank",
        "title": "工具还在被使用",
        "status": 409,
        "instance": "/_test/problem",
        "code": "TOOL_IN_USE",
        "request_id": "req-ext-1",
        "references": references,
    }
    assert "late" not in exc.extensions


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
