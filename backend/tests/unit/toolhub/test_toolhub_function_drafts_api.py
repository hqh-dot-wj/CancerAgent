"""函数工具的新建和草稿（不连数据库，docs/design/executor-v1.md 10.1、10.2、10.7、10.8）。

- 新建：201，ETag 是工具的；工具是 function、manual、认证 none、shared，草稿里是默认代码；同一事务
  里写全员「使用」的默认授权、审计和 outbox；同名 409；Idempotency-Key 回放第一次的结果；
- 草稿：GET 带代码和草稿的 ETag；PUT 带草稿的 If-Match，按规则校验（400 FUNCTION_SCHEMA_INVALID
  带 issues，记失败审计）；第一次发布以后改操作名 400 FUNCTION_OPERATION_IMMUTABLE；没变化时不加
  version、不记审计；
- 用在 MCP 工具上 409 TOOL_TYPE_MISMATCH；不存在 404。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.iam.permissions import EVERYONE, Level, ResourceType
from app.toolhub.admin.tools_views import tool_etag
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, ToolhubAdminApp, build_toolhub_admin_app
from tests.helpers.toolhub_admin_seed import make_tool
from tests.helpers.toolhub_function_support import (
    FakeFunctionExecutor,
    function_draft,
    function_tool,
    published,
)

pytestmark = pytest.mark.unit

MANAGE = ("tool.read", "tool.manage")


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    async with build_toolhub_admin_app(test_settings) as built:
        built.app.state.toolhub_functions = FakeFunctionExecutor()
        yield built


async def _admin(harness: ToolhubAdminApp) -> LoggedIn:
    return await harness.iam.login_as("admin", permissions=MANAGE)


def _draft_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "operation": "run",
        "description": "把文本转成大写。",
        "source": "def main(*, text: str, ctx) -> dict:\n    return {'result': text.upper()}",
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        "output_schema": None,
        "config_schema": {"type": "object", "properties": {}},
        "allowed_domains": [],
        "memory_mb": 256,
        "side_effect": True,
    }
    return body | overrides


def _seed(harness: ToolhubAdminApp, **draft: Any) -> str:
    tool = function_tool()
    harness.memory.add_function(tool, function_draft(tool, **draft))
    return tool.id


# ---------------------------------------------------------------- 新建


async def test_create_writes_tool_draft_grant_audit_and_event(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    body = {"name": "大写工具", "description": "把文本转成大写"}
    response = await admin.client.post(f"{API}/tools/functions", json=body)
    assert response.status_code == HTTPStatus.CREATED, response.text
    out = response.json()
    assert response.headers["ETag"] == out["etag"]
    assert (out["type"], out["source"], out["credential_mode"]) == ("function", "manual", "shared")
    assert out["auth"] == {"kind": "none", "header_names": [], "hint": None}
    assert (out["server_origin"], out["server_url_hint"], out["next_sync_at"]) == (None,) * 3
    assert (out["operation_count"], out["timeout_ms"]) == (0, 30_000)
    assert out["function"] == {
        "current_version_id": None,
        "current_version_number": None,
        "operation": None,
        "config": {
            "config_schema": {"type": "object", "properties": {}},
            "config": {},
            "secret_hints": {},
            "missing": [],
        },
    }
    draft = harness.memory.drafts[out["id"]]
    assert (draft.operation, draft.memory_mb, draft.side_effect) == ("run", 256, True)
    assert draft.input_schema["required"] == ["text"]
    assert draft.source.startswith("def main(*, text: str, ctx) -> dict:")
    grant = await harness.iam.store.get_resource_grant(ResourceType.TOOL, out["id"], EVERYONE)
    assert grant is not None
    assert grant.level == Level.USE
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.tool.register"
    assert audit.summary["type"] == "function"
    assert audit.summary["default_grant"]["level"] == int(Level.USE)
    assert harness.memory.topics() == ["toolhub.tool.changed"]


async def test_create_rejects_duplicate_names(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    harness.memory.add_tool(make_tool(name="CRM"))
    response = await admin.client.post(f"{API}/tools/functions", json={"name": "CRM"})
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "TOOL_NAME_DUPLICATE"
    (failure,) = harness.audit.detached_rows
    assert (failure.action, failure.error_code) == ("toolhub.tool.register", "TOOL_NAME_DUPLICATE")


async def test_create_replays_with_idempotency_key(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    headers = {"Idempotency-Key": "create-upper-1"}
    url = f"{API}/tools/functions"
    first = await admin.client.post(url, json={"name": "大写"}, headers=headers)
    second = await admin.client.post(url, json={"name": "大写"}, headers=headers)
    assert first.status_code == second.status_code == HTTPStatus.CREATED
    assert first.json()["id"] == second.json()["id"]
    assert len(harness.memory.tools) == 1


async def test_create_needs_manage(harness: ToolhubAdminApp) -> None:
    reader = await harness.iam.login_as("reader", permissions=("tool.read",))
    response = await reader.client.post(f"{API}/tools/functions", json={"name": "大写"})
    assert response.status_code == HTTPStatus.FORBIDDEN


# ---------------------------------------------------------------- 读草稿


async def test_get_draft_has_code_and_its_own_etag(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    response = await admin.client.get(f"{API}/tools/{tool_id}/function")
    assert response.status_code == HTTPStatus.OK
    out = response.json()
    assert response.headers["ETag"] == out["etag"]
    # 草稿的 ETag 和工具的是两个
    assert out["etag"] != tool_etag(harness.memory.tools[tool_id])
    assert (out["operation_locked"], out["current_version_number"]) == (False, None)
    assert "def main" in out["source"]


async def test_function_endpoints_reject_mcp_tools(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool = make_tool()
    harness.memory.add_tool(tool)
    response = await admin.client.get(f"{API}/tools/{tool.id}/function")
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "TOOL_TYPE_MISMATCH"
    missing = await admin.client.get(f"{API}/tools/tool_missing/function")
    assert missing.status_code == HTTPStatus.NOT_FOUND
    assert missing.json()["code"] == "TOOL_NOT_FOUND"


# ---------------------------------------------------------------- 改草稿


async def _put(admin: LoggedIn, tool_id: str, body: dict[str, Any], etag: str | None) -> Any:
    headers = {"If-Match": etag} if etag is not None else {}
    return await admin.client.put(f"{API}/tools/{tool_id}/function", json=body, headers=headers)


async def _etag(admin: LoggedIn, tool_id: str) -> str:
    response = await admin.client.get(f"{API}/tools/{tool_id}/function")
    return str(response.json()["etag"])


async def test_update_replaces_the_draft(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    etag = await _etag(admin, tool_id)
    body = _draft_body(allowed_domains=["API.Example.com"], memory_mb=512, side_effect=False)
    response = await _put(admin, tool_id, body, etag)
    assert response.status_code == HTTPStatus.OK, response.text
    out = response.json()
    assert out["allowed_domains"] == ["api.example.com"]
    assert (out["memory_mb"], out["side_effect"]) == (512, False)
    assert out["etag"] != etag
    assert response.headers["ETag"] == out["etag"]
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.function.update"
    assert "source" in audit.summary["changed"]
    assert "def main" not in str(audit.summary)
    # 没有变化：不加 version、不记审计
    again = await _put(admin, tool_id, body, out["etag"])
    assert again.json()["etag"] == out["etag"]
    assert len(harness.audit.rows) == 1
    # 草稿不影响线上，不写 outbox
    assert harness.memory.events == []


async def test_update_needs_the_draft_etag(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    missing = await _put(admin, tool_id, _draft_body(), None)
    assert missing.status_code == HTTPStatus.PRECONDITION_REQUIRED
    stale = await _put(admin, tool_id, _draft_body(), '"tool_function_draft:x:9"')
    assert stale.status_code == HTTPStatus.PRECONDITION_FAILED


async def test_update_reports_every_issue_with_a_pointer(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    body = _draft_body(
        input_schema={"type": "object", "properties": {"text": {"oneOf": []}}},
        config_schema={"type": "object", "properties": {"path": {"type": "string"}}},
        allowed_domains=["example.com", "10.0.0.1"],
    )
    response = await _put(admin, tool_id, body, await _etag(admin, tool_id))
    assert response.status_code == HTTPStatus.BAD_REQUEST
    problem = response.json()
    assert problem["code"] == "FUNCTION_SCHEMA_INVALID"
    assert [issue["path"] for issue in problem["issues"]] == [
        "/input_schema/properties/text/type",
        "/input_schema/properties/text/oneOf",
        "/input_schema/additionalProperties",
        "/config_schema/properties/path",
        "/allowed_domains/1",
    ]
    (failure,) = harness.audit.detached_rows
    assert (failure.action, failure.error_code) == (
        "toolhub.function.update",
        "FUNCTION_SCHEMA_INVALID",
    )


async def test_domains_the_egress_proxy_refuses_are_rejected(harness: ToolhubAdminApp) -> None:
    """出口代理登记时会拒的写法，保存时就拒掉，不留到调用时报「执行服务暂时不可用」。"""
    admin = await _admin(harness)
    tool_id = _seed(harness)
    domains = ["api.example.com", "api.example.0x1f", "*.com", "a_b.example.com", "[::1]"]
    body = _draft_body(allowed_domains=domains)
    response = await _put(admin, tool_id, body, await _etag(admin, tool_id))
    assert response.status_code == HTTPStatus.BAD_REQUEST
    problem = response.json()
    assert problem["code"] == "FUNCTION_SCHEMA_INVALID"
    paths = [issue["path"] for issue in problem["issues"]]
    assert paths == [
        "/allowed_domains/1",
        "/allowed_domains/2",
        "/allowed_domains/3",
        "/allowed_domains/4",
    ]
    assert harness.memory.drafts[tool_id].allowed_domains == []


async def test_ctx_is_reserved_and_source_size_counts_bytes(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    schema = _draft_body()["input_schema"]
    schema["properties"]["ctx"] = {"type": "object"}
    big = "#" + "字" * (90 * 1024)  # 不到 256K 个字符，按 UTF-8 超过 256 KiB
    response = await _put(
        admin, tool_id, _draft_body(input_schema=schema, source=big), await _etag(admin, tool_id)
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST
    paths = [issue["path"] for issue in response.json()["issues"]]
    assert paths == ["/source", "/input_schema/properties/ctx"]


async def test_operation_is_locked_after_the_first_publish(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool, draft, version, operation = published()
    harness.memory.add_function(tool, draft, version, operation)
    etag = await _etag(admin, tool.id)
    response = await _put(admin, tool.id, _draft_body(operation="renamed"), etag)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "FUNCTION_OPERATION_IMMUTABLE"
    ok = await _put(admin, tool.id, _draft_body(description="新的说明"), etag)
    assert ok.status_code == HTTPStatus.OK
    assert (ok.json()["operation_locked"], ok.json()["current_version_number"]) == (True, 1)
