"""从仓库装的工具用别的来源的接口（不连数据库，docs/design/store-v1.md 7.1、7.7）。

- 函数的草稿、分析、试运行、发布、版本、回滚、配置，操作的复核和开关：409 TOOL_TYPE_MISMATCH，什么都
  不改。换连接、同步要真实数据库，在 tests/integration/test_toolhub_package_tools_pg.py；
- 操作的列表、目录和详情照常能看，都带有没有副作用。停用时列表是空的，只有 tool.read 的人在版本
  页签的权限里看。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.toolhub.admin.tools_views import tool_etag
from app.toolhub.enums import ToolStatus
from tests.helpers.agentpkg import SamplePackage, function_package, operation, skill_package
from tests.helpers.toolhub_function_support import SOURCE, FakeFunctionExecutor
from tests.helpers.toolhub_package_app import TOOLS, PackageScene, package_scene

pytestmark = pytest.mark.unit

KINDS = pytest.mark.parametrize("make", [function_package, skill_package])
OBJECT = {"type": "object", "properties": {}}
DRAFT = {"operation": "run", "source": SOURCE, "input_schema": OBJECT, "config_schema": OBJECT}
SCRIPT_ARGUMENTS = {"args", "files"}


@pytest.fixture
async def scene(test_settings: Settings) -> AsyncIterator[PackageScene]:
    async with package_scene(test_settings) as built:
        built.harness.app.state.toolhub_functions = FakeFunctionExecutor()
        yield built


# ---------------------------------------------------------------- 只给后台编写的函数工具


@KINDS
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "", None),
        ("PUT", "", DRAFT),
        ("POST", "/analyze", {"source": SOURCE}),
        ("POST", "/test", {"target": "current"}),
        ("POST", "/publish", {}),
        ("GET", "/versions", None),
        ("GET", "/versions/fnv_1", None),
        ("POST", "/versions/fnv_1/activate", None),
        ("PUT", "/config", {"config": {}}),
    ],
    ids=[
        "draft",
        "save-draft",
        "analyze",
        "test",
        "publish",
        "versions",
        "version",
        "rollback",
        "config",
    ],
)
async def test_function_apis_are_for_authored_functions(
    scene: PackageScene,
    make: Callable[..., SamplePackage],
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    tool = scene.seed(make()).tool
    headers = {"If-Match": tool_etag(tool)}

    response = await scene.admin.client.request(
        method, f"{TOOLS}/{tool.id}/function{path}", json=body, headers=headers
    )

    assert (response.status_code, response.json()["code"]) == (409, "TOOL_TYPE_MISMATCH")
    assert tool.version == 1
    assert scene.memory.events == []
    assert scene.harness.audit.rows == []


@KINDS
async def test_operations_are_not_reviewed_or_toggled(
    scene: PackageScene, make: Callable[..., SamplePackage]
) -> None:
    """副作用由清单定，下次换版本会整行重写；要停用就停用工具。"""
    installed = scene.seed(make())
    row = installed.operations[0]
    before = (row.side_effect, row.enabled, row.review_status)
    url = f"{TOOLS}/{installed.tool.id}/operations/{row.name}"
    approve = {"definition_hash": row.current_hash, "side_effect": True, "enabled": False}

    refused = [
        await scene.admin.client.patch(url, json={"side_effect": True}),
        await scene.admin.client.patch(url, json={"enabled": False}),
        await scene.admin.client.post(f"{url}/approve", json=approve),
    ]

    codes = [(response.status_code, response.json()["code"]) for response in refused]
    assert codes == [(409, "TOOL_TYPE_MISMATCH")] * 3
    assert (row.side_effect, row.enabled, row.review_status) == before
    assert scene.memory.events == []


# ---------------------------------------------------------------- 照常能看


async def test_readers_see_which_operations_have_side_effects(scene: PackageScene) -> None:
    package = function_package(operations=[operation(), operation("send", side_effect=True)])
    tool = scene.seed(package).tool
    reader = await scene.harness.iam.login_as("reader", permissions=["tool.read"])

    items = (await reader.client.get(f"{TOOLS}/{tool.id}/operations")).json()

    assert [(item["operation"], item["side_effect"]) for item in items] == [
        ("count_words", False),
        ("send", True),
    ]
    assert items[0]["input_schema"] == operation()["inputSchema"]
    assert items[0]["timeout_ms"] == tool.timeout_ms


async def test_scripts_are_listed_like_operations(scene: PackageScene) -> None:
    tool = scene.seed(skill_package()).tool
    client = scene.admin.client

    items = (await client.get(f"{TOOLS}/{tool.id}/operations")).json()
    catalog = (await client.get(f"{TOOLS}/{tool.id}/catalog")).json()
    detail = (await client.get(f"{TOOLS}/{tool.id}/operations/publish")).json()

    assert [(item["operation"], item["side_effect"]) for item in items] == [
        ("check_video", False),
        ("publish", True),
    ]
    assert set(items[0]["input_schema"]["properties"]) == SCRIPT_ARGUMENTS
    assert [
        (item["operation"], item["side_effect"], item["review_status"], item["enabled"])
        for item in catalog
    ] == [("check_video", False, "approved", True), ("publish", True, "approved", True)]
    assert (detail["side_effect"], detail["approved_hash"]) == (True, detail["current_hash"])


async def test_side_effects_of_a_disabled_tool_are_in_its_permissions(scene: PackageScene) -> None:
    """刚装上是停用的，还没有能调用的操作。"""
    tool = scene.seed(skill_package(), status=ToolStatus.DISABLED.value).tool
    reader = await scene.harness.iam.login_as("reader", permissions=["tool.read"])

    operations = await reader.client.get(f"{TOOLS}/{tool.id}/operations")
    package = await reader.client.get(f"{TOOLS}/{tool.id}/package")

    assert (operations.status_code, operations.json()) == (HTTPStatus.OK, [])
    assert package.json()["permissions"]["actions"] == [
        {"name": "check_video", "side_effect": False},
        {"name": "publish", "side_effect": True},
    ]
