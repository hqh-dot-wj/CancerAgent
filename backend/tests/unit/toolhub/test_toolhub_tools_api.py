"""工具接口：守卫、请求校验、查库之前就能判定的业务错误和失败审计（不连数据库）。

用到数据库的（注册、修改、启停、删除、同步、引用、ETag）在
tests/integration/test_toolhub_tools_pg.py。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.toolhub.execution import egress
from app.toolhub.execution.egress import CheckedTarget, TargetNotAllowedError
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, ToolhubAdminApp, build_toolhub_admin_app

pytestmark = pytest.mark.unit

TOOLS = f"{API}/tools"
TEST_CONNECTION = f"{TOOLS}/test-connection"
MANAGE = ("tool.read", "tool.manage")
SERVER = "https://mcp.example.com/mcp?key=secret-in-query-0123"
HASH = "a" * 64


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    async with build_toolhub_admin_app(test_settings) as built:
        yield built


@pytest.fixture
async def admin(harness: ToolhubAdminApp) -> LoggedIn:
    return await harness.iam.login_as("admin", permissions=MANAGE)


@pytest.fixture
def checked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """记下校验过的地址；不放行任何目标，保证测试里不会真的连出去。"""
    seen: list[str] = []

    async def deny(url: str, settings: Settings) -> CheckedTarget:
        seen.append(url)
        raise TargetNotAllowedError("解析出的 IP 受限", reason=egress.REASON_IP)

    monkeypatch.setattr(egress, "check_target_url", deny)
    return seen


def _create_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "天气服务",
        "server_url": SERVER,
        "auth": {"kind": "bearer", "token": "tok-abcdefghijklmnop"},
        "operations": [
            {"name": "get_weather", "definition_hash": HASH, "enabled": True, "side_effect": False}
        ],
    }
    body.update(overrides)
    return body


# ---------------------------------------------------------------- 守卫


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", TEST_CONNECTION),
        ("post", TOOLS),
        ("patch", f"{TOOLS}/tool_x"),
        ("put", f"{TOOLS}/tool_x/connection"),
        ("post", f"{TOOLS}/tool_x/enable"),
        ("post", f"{TOOLS}/tool_x/disable"),
        ("delete", f"{TOOLS}/tool_x"),
        ("post", f"{TOOLS}/tool_x/sync"),
    ],
)
async def test_writes_require_tool_manage(harness: ToolhubAdminApp, method: str, path: str) -> None:
    reader = await harness.iam.login_as("reader", permissions=("tool.read",))
    response = await reader.client.request(method.upper(), path, json={})
    assert response.status_code == HTTPStatus.FORBIDDEN
    assert "authz.denied" in harness.actions()


@pytest.mark.parametrize("path", [TOOLS, f"{TOOLS}/tool_x", f"{TOOLS}/tool_x/references"])
async def test_reads_require_tool_read(harness: ToolhubAdminApp, path: str) -> None:
    nobody = await harness.iam.login_as("nobody")
    response = await nobody.client.get(path)
    assert response.status_code == HTTPStatus.FORBIDDEN


async def test_anonymous_is_rejected(harness: ToolhubAdminApp) -> None:
    response = await harness.iam.client().post(TEST_CONNECTION, json={})
    assert response.status_code == HTTPStatus.UNAUTHORIZED


# ---------------------------------------------------------------- 请求校验


@pytest.mark.parametrize(
    "body",
    [
        {"server_url": SERVER},
        {"server_url": SERVER, "auth": {"kind": "oauth"}},
        {"server_url": SERVER, "auth": {"kind": "bearer", "token": "a\r\nX-Evil: 1"}},
        {"server_url": SERVER, "auth": {"kind": "headers", "headers": []}},
        {
            "server_url": SERVER,
            "auth": {
                "kind": "headers",
                "headers": [{"name": "X-Key", "value": "1"}, {"name": "x-key", "value": "2"}],
            },
        },
        {"server_url": "x" * 3000, "auth": {"kind": "none"}},
    ],
)
async def test_invalid_connection_bodies_are_422(admin: LoggedIn, body: dict[str, Any]) -> None:
    response = await admin.client.post(TEST_CONNECTION, json=body)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


async def test_invalid_create_bodies_are_422(admin: LoggedIn) -> None:
    duplicated = _create_body(
        operations=[
            {"name": "a", "definition_hash": HASH, "enabled": True, "side_effect": True},
            {"name": "a", "definition_hash": HASH, "enabled": True, "side_effect": True},
        ]
    )
    for body in (duplicated, _create_body(timeout_ms=10), _create_body(name="")):
        response = await admin.client.post(TOOLS, json=body)
        assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, body


# ---------------------------------------------------------------- 业务错误（查库之前）


@pytest.mark.parametrize(
    "name", ["Host", "Proxy-Authorization", "Mcp-Session-Id", "MCP-Protocol-Version"]
)
async def test_forbidden_auth_header_is_400(
    harness: ToolhubAdminApp, admin: LoggedIn, checked: list[str], name: str
) -> None:
    body = {
        "server_url": SERVER,
        "auth": {"kind": "headers", "headers": [{"name": name, "value": "v"}]},
    }
    response = await admin.client.post(TEST_CONNECTION, json=body)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "HEADER_NOT_ALLOWED"
    assert checked == []


async def test_url_rejected_by_the_egress_rules_is_400_without_the_full_url(
    admin: LoggedIn, checked: list[str]
) -> None:
    response = await admin.client.post(
        TEST_CONNECTION, json={"server_url": SERVER, "auth": {"kind": "none"}}
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST
    problem = response.json()
    assert problem["code"] == "TOOL_URL_NOT_ALLOWED"
    assert "secret-in-query" not in response.text
    assert checked == [SERVER]


async def test_malformed_url_is_400(admin: LoggedIn, checked: list[str]) -> None:
    response = await admin.client.post(
        TEST_CONNECTION, json={"server_url": "not a url", "auth": {"kind": "none"}}
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "TOOL_URL_NOT_ALLOWED"
    assert checked == []


async def test_per_binding_with_no_auth_is_400_and_audited(
    harness: ToolhubAdminApp, admin: LoggedIn, checked: list[str]
) -> None:
    body = _create_body(auth={"kind": "none"}, credential_mode="per_binding")
    response = await admin.client.post(TOOLS, json=body)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "CREDENTIAL_MODE_MISMATCH"
    (row,) = [row for row in harness.audit.detached_rows if row.action == "toolhub.tool.register"]
    assert row.outcome == "failure"
    assert row.error_code == "CREDENTIAL_MODE_MISMATCH"
    assert "tok-" not in str(row.summary)


async def test_register_with_forbidden_header_is_audited_without_values(
    harness: ToolhubAdminApp, admin: LoggedIn, checked: list[str]
) -> None:
    auth = {"kind": "headers", "headers": [{"name": "Host", "value": "secret-header-value"}]}
    response = await admin.client.post(TOOLS, json=_create_body(auth=auth))
    assert response.json()["code"] == "HEADER_NOT_ALLOWED"
    rows = [row for row in harness.audit.detached_rows if row.action == "toolhub.tool.register"]
    assert rows
    assert "secret-header-value" not in str([row.summary for row in rows])
