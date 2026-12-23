"""函数工具的代码和密钥不外泄（不连数据库，docs/design/executor-v1.md 10.7、10.8）。

- 代码（草稿、某个版本）只给 tool.manage：只有 tool.read 的 403，版本列表能看但不带代码；只对工具
  有 use 的搭建者两样都看不到；写接口一律要 tool.manage；
- 审计摘要里没有代码、参数、输出和密钥明文：走一遍新建、改草稿、发布、配置、试运行、回滚，逐条查；
- 响应里也没有密钥明文，只有脱敏提示。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.toolhub.admin.tools_views import tool_etag
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, ToolhubAdminApp, build_toolhub_admin_app
from tests.helpers.toolhub_function_support import (
    SECRET_VALUE,
    FakeFunctionExecutor,
    analyzed,
    function_version,
    parameter,
    published,
    run_result,
    secret_config_schema,
)

pytestmark = pytest.mark.security

MANAGE = ("tool.read", "tool.manage")
# 代码里的标记：审计、响应里出现它就说明代码漏出去了
CODE_MARK = "code-marker-7f3a"
ARGUMENT_MARK = "argument-marker-91c2"
OUTPUT_MARK = "output-marker-5d0e"
SOURCE = f'''def main(*, text: str, ctx) -> dict:
    """把文本转成大写。"""
    marker = "{CODE_MARK}"
    return {{"result": text.upper()}}
'''


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    async with build_toolhub_admin_app(test_settings) as built:
        built.app.state.toolhub_functions = FakeFunctionExecutor()
        yield built


def _seed(harness: ToolhubAdminApp) -> tuple[str, str]:
    tool, draft, version, operation = published(source=SOURCE)
    older = function_version(tool, 2, source=SOURCE)
    harness.memory.add_function(tool, draft, version, older, operation)
    return tool.id, version.id


@pytest.mark.parametrize("permissions", [("tool.read",), ()])
async def test_code_needs_manage(harness: ToolhubAdminApp, permissions: tuple[str, ...]) -> None:
    tool_id, version_id = _seed(harness)
    user = await harness.iam.login_as("someone", permissions=permissions)
    if not permissions:
        # 只对这个工具有 use 的搭建者
        await harness.grant_tool_use(user.user, harness.memory.tools[tool_id])
    base = f"{API}/tools/{tool_id}/function"
    for url in (base, f"{base}/versions/{version_id}"):
        response = await user.client.get(url)
        assert response.status_code == HTTPStatus.FORBIDDEN, url
        assert CODE_MARK not in response.text
    listed = await user.client.get(f"{base}/versions")
    if permissions:
        assert listed.status_code == HTTPStatus.OK
        assert CODE_MARK not in listed.text
        assert all("source" not in item for item in listed.json()["items"])
    else:
        assert listed.status_code == HTTPStatus.FORBIDDEN


async def test_writes_need_manage(harness: ToolhubAdminApp) -> None:
    tool_id, version_id = _seed(harness)
    reader = await harness.iam.login_as("reader", permissions=("tool.read",))
    base = f"{API}/tools/{tool_id}/function"
    calls: list[tuple[str, str, dict[str, Any]]] = [
        ("POST", f"{API}/tools/functions", {"name": "大写"}),
        ("PUT", base, {}),
        ("POST", f"{base}/analyze", {"source": SOURCE}),
        ("POST", f"{base}/test", {"arguments": {"text": "a"}}),
        ("POST", f"{base}/publish", {}),
        ("POST", f"{base}/versions/{version_id}/activate", {}),
        ("PUT", f"{base}/config", {}),
    ]
    for method, url, body in calls:
        response = await reader.client.request(method, url, json=body)
        assert response.status_code == HTTPStatus.FORBIDDEN, (method, url)
    assert _executor(harness).runs == []
    assert _executor(harness).analyzed_sources == []


def _executor(harness: ToolhubAdminApp) -> FakeFunctionExecutor:
    executor = harness.app.state.toolhub_functions
    assert isinstance(executor, FakeFunctionExecutor)
    return executor


async def _flow(harness: ToolhubAdminApp, admin: LoggedIn) -> list[Any]:
    """新建、改草稿、发布、配置、试运行（成功、出错、被拒）、再发布、回滚，返回所有响应。"""
    created = await admin.client.post(f"{API}/tools/functions", json={"name": "大写"})
    tool_id = created.json()["id"]
    base = f"{API}/tools/{tool_id}/function"
    draft = (await admin.client.get(base)).json()
    body = {key: draft[key] for key in ("operation", "description", "input_schema")}
    body |= {"source": SOURCE, "config_schema": secret_config_schema()}
    updated = await admin.client.put(base, json=body, headers={"If-Match": draft["etag"]})
    first = await admin.client.post(
        f"{base}/publish", json={}, headers={"If-Match": updated.json()["etag"]}
    )
    etag = tool_etag(harness.memory.tools[tool_id])
    config = {"config": {"region": "us"}, "secrets": {"api_key": SECRET_VALUE}}
    configured = await admin.client.put(f"{base}/config", json=config, headers={"If-Match": etag})
    executor = _executor(harness)
    executor.result = run_result(output={"result": OUTPUT_MARK})
    trial = {"arguments": {"text": ARGUMENT_MARK}, "secrets": {"api_key": SECRET_VALUE}}
    succeeded = await admin.client.post(f"{base}/test", json=trial)
    executor.result = run_result(
        "failed", error_code="CODE_ERROR", error_type="ValueError", error_message="bad"
    )
    failed = await admin.client.post(f"{base}/test", json=trial)
    rejected = await admin.client.post(f"{base}/test", json={"arguments": {"text": 1}})
    update_again = body | {"description": "第二版"}
    executor.analysis = analyzed(parameter("text", schema={"type": "string"}))
    second_draft = (await admin.client.get(base)).json()["etag"]
    again = await admin.client.put(base, json=update_again, headers={"If-Match": second_draft})
    second = await admin.client.post(
        f"{base}/publish", json={}, headers={"If-Match": again.json()["etag"]}
    )
    activated = await admin.client.post(f"{base}/versions/{first.json()['id']}/activate")
    return [created, updated, first, configured, succeeded, failed, rejected, second, activated]


async def test_audit_summaries_carry_no_code_arguments_or_secrets(
    harness: ToolhubAdminApp,
) -> None:
    admin = await harness.iam.login_as("admin", permissions=MANAGE)
    responses = await _flow(harness, admin)
    assert [response.status_code for response in responses] == [
        HTTPStatus.CREATED,
        HTTPStatus.OK,
        HTTPStatus.OK,
        HTTPStatus.OK,
        HTTPStatus.OK,
        HTTPStatus.OK,
        HTTPStatus.BAD_REQUEST,
        HTTPStatus.OK,
        HTTPStatus.OK,
    ]
    actions = harness.actions()
    for action in (
        "toolhub.function.update",
        "toolhub.function.publish",
        "toolhub.function.config",
        "toolhub.function.test",
        "toolhub.function.activate",
    ):
        assert action in actions
    for row in harness.audit.all_rows():
        text = f"{row.summary} {row.resource_name}"
        for mark in (CODE_MARK, ARGUMENT_MARK, OUTPUT_MARK, SECRET_VALUE, "def main"):
            assert mark not in text, (row.action, mark)
    for response in responses:
        assert SECRET_VALUE not in response.text
