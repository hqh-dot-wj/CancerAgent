"""函数工具的试运行（不连数据库，docs/design/executor-v1.md 10.6、10.8）。

- 目标：默认草稿；current 而还没发布过 409 FUNCTION_NOT_PUBLISHED；
- 参数按目标的 input_schema 校验，不合 400 FUNCTION_ARGUMENTS_INVALID；
- 配置：默认用工具级的，请求里的 config 整份覆盖、secrets 逐项覆盖；per_binding 只用请求里的；
  缺必填项 400 FUNCTION_CONFIG_INVALID，密钥太短 400 SECRET_TOO_SHORT；带 default 的项补上；只交
  config_schema 里有的项；
- 交给沙箱的：目标的代码、内存、域名、output_schema，工具的 timeout_ms，每次新的 request_id；
- 用户代码出错照常 200；执行服务不可用 503 EXECUTOR_UNAVAILABLE；
- 审计 toolhub.function.test 走 record_detached，成功、失败、被拒都记，摘要里没有参数、输出和密钥。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.toolhub.enums import CredentialMode
from app.toolhub.execution.secrets import SecretColumn
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, CIPHER, ToolhubAdminApp, build_toolhub_admin_app
from tests.helpers.toolhub_function_support import (
    OTHER_SECRET_VALUE,
    SECRET_VALUE,
    FakeFunctionExecutor,
    function_draft,
    function_tool,
    published,
    run_result,
    sealed,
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


async def _test(admin: LoggedIn, tool_id: str, **body: Any) -> Any:
    payload = {"arguments": {"text": "hi"}} | body
    return await admin.client.post(f"{API}/tools/{tool_id}/function/test", json=payload)


def _seed_configured(harness: ToolhubAdminApp, **tool_fields: Any) -> str:
    """草稿带 secret_config_schema；工具级填了 limit 和 api_key，还有一个 schema 里没有的旧项。"""
    tool = function_tool(config={"limit": 5, "stale": "x"}, **tool_fields)
    tool.secret_enc, tool.secret_hints = sealed(
        CIPHER, SecretColumn.TOOL_CREDENTIAL, tool.id, {"api_key": SECRET_VALUE}
    )
    draft = function_draft(tool, config_schema=secret_config_schema())
    harness.memory.add_function(tool, draft)
    return tool.id


async def test_the_draft_runs_with_its_own_limits(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool = function_tool(timeout_ms=12_000)
    output_schema = {"type": "object", "properties": {"result": {"type": "string"}}}
    draft = function_draft(
        tool, memory_mb=512, allowed_domains=["api.example.com"], output_schema=output_schema
    )
    harness.memory.add_function(tool, draft)
    first = await _test(admin, tool.id)
    second = await _test(admin, tool.id)
    assert first.status_code == HTTPStatus.OK, first.text
    out = first.json()
    assert (out["status"], out["output"], out["error_code"]) == (
        "succeeded",
        {"result": "HI"},
        None,
    )
    assert out["stdout"] == {"text": "hello", "truncated": False, "total_bytes": 5}
    assert second.status_code == HTTPStatus.OK
    (code, invocation), (_, again) = _executor(harness).runs
    assert (code.source, code.memory_mb) == (draft.source, 512)
    assert (code.allowed_domains, code.output_schema) == (("api.example.com",), output_schema)
    assert (invocation.arguments, invocation.timeout_ms) == ({"text": "hi"}, 12_000)
    assert (invocation.config, invocation.secrets) == ({}, {})
    assert invocation.request_id and invocation.request_id != again.request_id
    assert harness.audit.rows == []
    audit = harness.audit.detached_rows[0]
    assert (audit.action, audit.outcome) == ("toolhub.function.test", "success")
    assert audit.summary == {
        "target": "draft",
        "status": "succeeded",
        "error_code": None,
        "elapsed_ms": 42,
    }
    assert harness.memory.events == []


async def test_current_runs_the_published_version(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool, draft, version, operation = published()
    draft.source = "def main(*, text: str, ctx) -> dict:\n    return {'draft': True}"
    harness.memory.add_function(tool, draft, version, operation)
    response = await _test(admin, tool.id, target="current")
    assert response.status_code == HTTPStatus.OK
    ((code, _),) = _executor(harness).runs
    assert code.source == version.source


async def test_current_needs_a_published_version(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool = function_tool()
    harness.memory.add_function(tool, function_draft(tool))
    response = await _test(admin, tool.id, target="current")
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "FUNCTION_NOT_PUBLISHED"
    (audit,) = harness.audit.detached_rows
    assert (audit.outcome, audit.error_code) == ("failure", "FUNCTION_NOT_PUBLISHED")
    assert audit.summary == {"target": "current", "status": "rejected"}


async def test_arguments_follow_the_input_schema(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool = function_tool()
    harness.memory.add_function(tool, function_draft(tool))
    response = await _test(admin, tool.id, arguments={"text": 3, "extra": True})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    problem = response.json()
    assert problem["code"] == "FUNCTION_ARGUMENTS_INVALID"
    paths = [issue["path"] for issue in problem["issues"]]
    assert "/arguments/text" in paths
    assert all(path.startswith("/arguments") for path in paths)
    assert _executor(harness).runs == []


async def test_stored_config_is_used_and_filtered(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed_configured(harness)
    response = await _test(admin, tool_id)
    assert response.status_code == HTTPStatus.OK, response.text
    ((_, invocation),) = _executor(harness).runs
    # region 用 default；stale 不在 config_schema 里，不交给沙箱
    assert invocation.config == {"region": "cn", "limit": 5}
    assert invocation.secrets == {"api_key": SECRET_VALUE}
    summary = str(harness.audit.detached_rows[0].summary)
    assert SECRET_VALUE not in summary
    assert "hi" not in summary


async def test_request_config_replaces_and_secrets_override(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed_configured(harness)
    body = {"config": {"region": "us"}, "secrets": {"api_key": OTHER_SECRET_VALUE}}
    response = await _test(admin, tool_id, **body)
    assert response.status_code == HTTPStatus.OK, response.text
    ((_, invocation),) = _executor(harness).runs
    assert invocation.config == {"region": "us"}
    assert invocation.secrets == {"api_key": OTHER_SECRET_VALUE}


async def test_per_binding_tools_only_use_request_values(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool = function_tool(credential_mode=CredentialMode.PER_BINDING.value)
    harness.memory.add_function(tool, function_draft(tool, config_schema=secret_config_schema()))
    missing = await _test(admin, tool.id)
    assert missing.status_code == HTTPStatus.BAD_REQUEST
    problem = missing.json()
    assert problem["code"] == "FUNCTION_CONFIG_INVALID"
    assert [issue["path"] for issue in problem["issues"]] == ["/secrets/api_key"]
    short = await _test(admin, tool.id, secrets={"api_key": "short"})
    assert short.status_code == HTTPStatus.BAD_REQUEST
    assert short.json()["code"] == "SECRET_TOO_SHORT"
    assert "short" not in short.text
    ok = await _test(admin, tool.id, secrets={"api_key": SECRET_VALUE}, config={"limit": 2})
    assert ok.status_code == HTTPStatus.OK, ok.text
    ((_, invocation),) = _executor(harness).runs
    assert invocation.config == {"region": "cn", "limit": 2}


async def test_config_values_are_type_checked(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed_configured(harness)
    response = await _test(admin, tool_id, config={"limit": "ten", "api_key": "x"})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    problem = response.json()
    assert problem["code"] == "FUNCTION_CONFIG_INVALID"
    assert [issue["path"] for issue in problem["issues"]] == ["/config/limit", "/config/api_key"]


async def test_user_errors_are_200_and_audited_as_failure(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool = function_tool()
    harness.memory.add_function(tool, function_draft(tool))
    _executor(harness).result = run_result(
        "failed", error_code="CODE_ERROR", error_type="ValueError", error_message="bad input"
    )
    response = await _test(admin, tool.id)
    assert response.status_code == HTTPStatus.OK
    out = response.json()
    assert (out["status"], out["error_code"]) == ("failed", "CODE_ERROR")
    assert out["error_message"] == "ValueError：bad input"
    assert out["traceback"] is not None
    (audit,) = harness.audit.detached_rows
    assert (audit.outcome, audit.error_code) == ("failure", "CODE_ERROR")


@pytest.mark.parametrize("code", ["SANDBOX_BUSY", "SANDBOX_ERROR", "ISOLATION_UNAVAILABLE"])
async def test_executor_failures_are_503(harness: ToolhubAdminApp, code: str) -> None:
    admin = await _admin(harness)
    tool = function_tool()
    harness.memory.add_function(tool, function_draft(tool))
    _executor(harness).result = run_result("failed", error_code=code, error_message="down")
    response = await _test(admin, tool.id)
    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert response.json()["code"] == "EXECUTOR_UNAVAILABLE"
    (audit,) = harness.audit.detached_rows
    assert audit.error_code == "EXECUTOR_UNAVAILABLE"


async def test_no_executor_is_503(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool = function_tool()
    harness.memory.add_function(tool, function_draft(tool))
    harness.app.state.toolhub_functions = None
    response = await _test(admin, tool.id)
    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert response.json()["code"] == "EXECUTOR_UNAVAILABLE"


async def test_trial_needs_manage(harness: ToolhubAdminApp) -> None:
    reader = await harness.iam.login_as("reader", permissions=("tool.read",))
    tool = function_tool()
    harness.memory.add_function(tool, function_draft(tool))
    response = await _test(reader, tool.id)
    assert response.status_code == HTTPStatus.FORBIDDEN
