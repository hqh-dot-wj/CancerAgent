"""函数工具的 analyze、发布、版本和回滚（不连数据库，docs/design/executor-v1.md 10.2、10.3、10.7）。

- analyze：按签名生成 schema 草稿；导入出错 400 FUNCTION_ANALYZE_FAILED（detail 是「异常类型：
  消息」）；没有 main 400 FUNCTION_SIGNATURE_MISMATCH；执行服务不可用 503 EXECUTOR_UNAVAILABLE；
- 发布：带草稿的 If-Match；建版本 1、指为当前版本，写操作行（定义取版本、复核通过、side_effect
  来源 admin）、required_config、outbox 和审计；草稿和当前版本相同时原样返回；签名对不上 400；
  吊销的 409；
- 版本列表新的在前、不含代码，tool.read 就能看；某个版本带代码；
- 回滚：当前版本指回旧版本，操作的定义、side_effect、required_config 跟着换；别的工具的版本 404；
- 函数工具的操作不走复核和改开关（409 TOOL_TYPE_MISMATCH），否则下次发布就被覆盖。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.toolhub.admin.function_analysis import ANALYZE_TIMEOUT_MS
from app.toolhub.enums import ToolStatus
from app.toolhub.mcp.discovery import definition_hash
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, ToolhubAdminApp, build_toolhub_admin_app
from tests.helpers.toolhub_admin_seed import make_tool
from tests.helpers.toolhub_function_support import (
    FakeFunctionExecutor,
    analyze_failed,
    analyzed,
    function_draft,
    function_tool,
    function_version,
    parameter,
    published,
    secret_config_schema,
)

pytestmark = pytest.mark.unit

MANAGE = ("tool.read", "tool.manage")


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    async with build_toolhub_admin_app(test_settings) as built:
        built.app.state.toolhub_functions = FakeFunctionExecutor()
        yield built


def _executor(harness: ToolhubAdminApp) -> FakeFunctionExecutor:
    executor = harness.app.state.toolhub_functions
    assert isinstance(executor, FakeFunctionExecutor)
    return executor


async def _admin(harness: ToolhubAdminApp) -> LoggedIn:
    return await harness.iam.login_as("admin", permissions=MANAGE)


def _seed(harness: ToolhubAdminApp, **draft: Any) -> str:
    tool = function_tool()
    harness.memory.add_function(tool, function_draft(tool, **draft))
    return tool.id


async def _publish(admin: LoggedIn, tool_id: str, note: str | None = None) -> Any:
    etag = (await admin.client.get(f"{API}/tools/{tool_id}/function")).json()["etag"]
    url = f"{API}/tools/{tool_id}/function/publish"
    return await admin.client.post(url, json={"note": note}, headers={"If-Match": etag})


# ---------------------------------------------------------------- analyze


async def test_analyze_builds_a_schema_draft(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    _executor(harness).analysis = analyzed(
        parameter("text", schema={"type": "string"}, description="要转换的文本"),
        parameter("times", schema={"type": "integer"}, has_default=True, default=1),
    )
    url = f"{API}/tools/{tool_id}/function/analyze"
    response = await admin.client.post(url, json={"source": "def main(*, text, times=1): ..."})
    assert response.status_code == HTTPStatus.OK, response.text
    out = response.json()
    assert out["description"] == "把文本转成大写。"
    assert out["input_schema"]["required"] == ["text"]
    assert out["input_schema"]["properties"]["times"] == {"type": "integer", "default": 1}
    assert out["warnings"] == []
    assert _executor(harness).analyze_timeouts == [ANALYZE_TIMEOUT_MS]
    assert harness.memory.drafts[tool_id].source != "def main(*, text, times=1): ..."


@pytest.mark.parametrize(
    ("result", "status", "code", "detail"),
    [
        (analyze_failed(), HTTPStatus.BAD_REQUEST, "FUNCTION_ANALYZE_FAILED", "SyntaxError："),
        (analyzed(found=False), HTTPStatus.BAD_REQUEST, "FUNCTION_SIGNATURE_MISMATCH", "main"),
        (
            analyze_failed("TIMEOUT", None, ""),
            HTTPStatus.BAD_REQUEST,
            "FUNCTION_ANALYZE_FAILED",
            "超时",
        ),
        (
            analyze_failed("SANDBOX_BUSY", None, "busy"),
            HTTPStatus.SERVICE_UNAVAILABLE,
            "EXECUTOR_UNAVAILABLE",
            None,
        ),
    ],
)
async def test_analyze_failures(
    harness: ToolhubAdminApp, result: Any, status: int, code: str, detail: str | None
) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    _executor(harness).analysis = result
    url = f"{API}/tools/{tool_id}/function/analyze"
    response = await admin.client.post(url, json={"source": "def main(): pass"})
    assert response.status_code == status
    problem = response.json()
    assert problem["code"] == code
    if detail is not None:
        assert detail in problem["detail"]
        assert problem["issues"][0]["path"] == "/source"


async def test_analyze_without_an_executor_is_503(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    harness.app.state.toolhub_functions = None
    url = f"{API}/tools/{tool_id}/function/analyze"
    response = await admin.client.post(url, json={"source": "def main(): pass"})
    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert response.json()["code"] == "EXECUTOR_UNAVAILABLE"


# ---------------------------------------------------------------- 发布


async def test_first_publish_writes_version_operation_and_event(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness, config_schema=secret_config_schema(), side_effect=False)
    response = await _publish(admin, tool_id, note="第一版")
    assert response.status_code == HTTPStatus.OK, response.text
    out = response.json()
    assert (out["number"], out["current"], out["note"], out["operation"]) == (
        1,
        True,
        "第一版",
        "run",
    )
    assert len(out["source_sha256"]) == 64
    tool = harness.memory.tools[tool_id]
    assert tool.current_version_id == out["id"]
    assert tool.required_config == ["api_key"]
    assert tool.version == 2
    (operation,) = [row for row in harness.memory.operations if row.tool_id == tool_id]
    definition = operation.current_definition
    assert definition == {
        "title": "run",
        "description": "把文本转成大写。",
        "inputSchema": harness.memory.drafts[tool_id].input_schema,
        "outputSchema": None,
        "annotations": {},
    }
    assert operation.approved_definition == definition
    assert operation.current_hash == operation.approved_hash == definition_hash(definition)
    assert (operation.review_status, operation.enabled) == ("approved", True)
    assert (operation.side_effect, operation.side_effect_source) == (False, "admin")
    assert operation.approved_by == admin.user.id
    version = harness.memory.versions[out["id"]]
    assert version.analysis["found"] is True
    assert harness.memory.events == [
        (
            "toolhub.operations.changed",
            {"tool_id": tool_id, "operations": [{"name": "run", "review_status": "approved"}]},
        )
    ]
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.function.publish"
    assert audit.summary == {
        "number": 1,
        "operation": "run",
        "source_sha256": out["source_sha256"],
    }


async def test_publishing_the_same_draft_returns_the_current_version(
    harness: ToolhubAdminApp,
) -> None:
    admin = await _admin(harness)
    tool, draft, version, operation = published()
    harness.memory.add_function(tool, draft, version, operation)
    _executor(harness).analysis = analyze_failed("SANDBOX_ERROR", None, "down")
    response = await _publish(admin, tool.id)
    assert response.status_code == HTTPStatus.OK
    assert (response.json()["id"], response.json()["number"]) == (version.id, 1)
    assert len(harness.memory.versions) == 1
    assert _executor(harness).analyzed_sources == []
    assert harness.memory.events == []


async def test_second_publish_updates_the_one_operation(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool, draft, version, operation = published()
    harness.memory.add_function(tool, draft, version, operation)
    draft.description = "新的说明"
    draft.side_effect = False
    response = await _publish(admin, tool.id)
    assert response.json()["number"] == 2
    (row,) = [item for item in harness.memory.operations if item.tool_id == tool.id]
    assert row.current_definition["description"] == "新的说明"
    assert row.side_effect is False
    assert tool.current_version_id == response.json()["id"]


async def test_publish_checks_the_signature(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    _executor(harness).analysis = analyzed(parameter("message", schema={"type": "string"}))
    response = await _publish(admin, tool_id)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    problem = response.json()
    assert problem["code"] == "FUNCTION_SIGNATURE_MISMATCH"
    assert [issue["path"] for issue in problem["issues"]] == [
        "/input_schema/properties",
        "/input_schema/properties/text",
        "/input_schema/required",
    ]
    assert harness.memory.versions == {}
    (failure,) = harness.audit.detached_rows
    assert failure.action == "toolhub.function.publish"


async def test_publish_validates_the_stored_draft(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness, input_schema={"type": "object"})
    response = await _publish(admin, tool_id)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "FUNCTION_SCHEMA_INVALID"
    assert _executor(harness).analyzed_sources == []


async def test_publish_checks_stored_domains_as_they_are(harness: ToolhubAdminApp) -> None:
    """版本原样复制草稿：库里的写法不合出口代理的规则就不能发布，不在发布时悄悄规范化。"""
    admin = await _admin(harness)
    tool_id = _seed(harness, allowed_domains=["api.example.com", "API.example.com."])
    response = await _publish(admin, tool_id)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    problem = response.json()
    assert problem["code"] == "FUNCTION_SCHEMA_INVALID"
    assert [issue["path"] for issue in problem["issues"]] == ["/allowed_domains/1"]
    assert harness.memory.versions == {}
    assert _executor(harness).analyzed_sources == []


async def test_publish_needs_the_draft_etag_and_an_executor(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    url = f"{API}/tools/{tool_id}/function/publish"
    assert (await admin.client.post(url, json={})).status_code == HTTPStatus.PRECONDITION_REQUIRED
    harness.app.state.toolhub_functions = None
    response = await _publish(admin, tool_id)
    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert response.json()["code"] == "EXECUTOR_UNAVAILABLE"


async def test_revoked_tools_cannot_publish(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    harness.memory.tools[tool_id].status = ToolStatus.REVOKED.value
    response = await _publish(admin, tool_id)
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "TOOL_REVOKED"


# ---------------------------------------------------------------- 版本与回滚


def _seed_versions(harness: ToolhubAdminApp) -> tuple[str, list[str]]:
    tool, draft, first, operation = published(side_effect=True)
    second = function_version(tool, 2, description="第二版", side_effect=False)
    third = function_version(tool, 3, config_schema=secret_config_schema())
    tool.current_version_id = third.id
    harness.memory.add_function(tool, draft, first, second, third, operation)
    return tool.id, [first.id, second.id, third.id]


async def test_versions_are_listed_newest_first_without_code(harness: ToolhubAdminApp) -> None:
    reader = await harness.iam.login_as("reader", permissions=("tool.read",))
    tool_id, ids = _seed_versions(harness)
    url = f"{API}/tools/{tool_id}/function/versions"
    first = (await reader.client.get(url, params={"limit": 2})).json()
    assert [item["number"] for item in first["items"]] == [3, 2]
    assert [item["current"] for item in first["items"]] == [True, False]
    assert (first["total"], first["has_more"]) == (3, True)
    assert "source" not in first["items"][0]
    rest = (await reader.client.get(url, params={"cursor": first["next_cursor"]})).json()
    assert [item["id"] for item in rest["items"]] == [ids[0]]
    assert (rest["has_more"], rest["next_cursor"]) == (False, None)
    bad = await reader.client.get(url, params={"cursor": "not-a-cursor"})
    assert bad.status_code == HTTPStatus.BAD_REQUEST


async def test_a_version_has_its_code(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id, ids = _seed_versions(harness)
    response = await admin.client.get(f"{API}/tools/{tool_id}/function/versions/{ids[1]}")
    assert response.status_code == HTTPStatus.OK
    assert (response.json()["description"], response.json()["current"]) == ("第二版", False)
    assert "def main" in response.json()["source"]
    other_id = _seed(harness)
    stray = await admin.client.get(f"{API}/tools/{other_id}/function/versions/{ids[1]}")
    assert stray.status_code == HTTPStatus.NOT_FOUND
    assert stray.json()["code"] == "FUNCTION_VERSION_NOT_FOUND"


async def test_activate_switches_definition_side_effect_and_required(
    harness: ToolhubAdminApp,
) -> None:
    admin = await _admin(harness)
    tool_id, ids = _seed_versions(harness)
    url = f"{API}/tools/{tool_id}/function/versions/{ids[1]}/activate"
    response = await admin.client.post(url)
    assert response.status_code == HTTPStatus.OK, response.text
    out = response.json()
    assert response.headers["ETag"] == out["etag"]
    assert (out["function"]["current_version_number"], out["function"]["operation"]) == (2, "run")
    tool = harness.memory.tools[tool_id]
    assert (tool.current_version_id, tool.required_config) == (ids[1], [])
    (row,) = [item for item in harness.memory.operations if item.tool_id == tool_id]
    assert row.current_definition["description"] == "第二版"
    assert row.side_effect is False
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.function.activate"
    assert (audit.summary["number"], audit.summary["previous_number"]) == (2, 3)
    assert harness.memory.topics() == ["toolhub.operations.changed"]
    # 已经是当前版本：原样返回
    again = await admin.client.post(url)
    assert again.status_code == HTTPStatus.OK
    assert len(harness.audit.rows) == 1


async def test_activate_rejects_other_tools_versions_and_revoked_tools(
    harness: ToolhubAdminApp,
) -> None:
    admin = await _admin(harness)
    tool_id, ids = _seed_versions(harness)
    other_id = _seed(harness)
    stray = await admin.client.post(f"{API}/tools/{other_id}/function/versions/{ids[0]}/activate")
    assert stray.status_code == HTTPStatus.NOT_FOUND
    harness.memory.tools[tool_id].status = ToolStatus.REVOKED.value
    url = f"{API}/tools/{tool_id}/function/versions/{ids[0]}/activate"
    revoked = await admin.client.post(url)
    assert revoked.status_code == HTTPStatus.CONFLICT
    assert revoked.json()["code"] == "TOOL_REVOKED"


async def test_versions_of_mcp_tools_are_type_mismatch(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool = make_tool()
    harness.memory.add_tool(tool)
    response = await admin.client.get(f"{API}/tools/{tool.id}/function/versions")
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "TOOL_TYPE_MISMATCH"


async def test_function_operations_are_not_reviewed_or_toggled(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool, draft, version, operation = published()
    harness.memory.add_function(tool, draft, version, operation)
    side_effect, enabled = operation.side_effect, operation.enabled
    url = f"{API}/tools/{tool.id}/operations/{operation.name}"
    patched = await admin.client.patch(url, json={"side_effect": not side_effect})
    approve = {"definition_hash": operation.current_hash, "side_effect": False, "enabled": False}
    approved = await admin.client.post(f"{url}/approve", json=approve)
    for response in (patched, approved):
        assert response.status_code == HTTPStatus.CONFLICT
        assert response.json()["code"] == "TOOL_TYPE_MISMATCH"
    assert (operation.side_effect, operation.enabled) == (side_effect, enabled)
