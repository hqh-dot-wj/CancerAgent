"""GET /tools/{id}/package 和 ToolOut.package（不连数据库，docs/design/store-v1.md 7.7、12.2）。

- 保留的版本：后装的在前，带和当前版本的权限差异、吊销信息；
- 更高的版本：目录里已发布的，正式版和预发布版都列；
- 工具摘要：latest_version 只在有更高的正式版、而且启用了仓库时才有值，撤回和吊销看目录；
- 目录里没有这个包时照样能看。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.core.utils import utcnow
from app.toolhub.enums import PackageVersionStatus
from app.toolhub.tables import InstalledToolTable
from tests.helpers.agentpkg import (
    FUNCTION_PACKAGE,
    PUBLISHER,
    PUBLISHER_DISPLAY_NAME,
    config_schema,
    function_package,
    operation,
    skill_package,
)
from tests.helpers.toolhub_admin_seed import ADMIN_ID, make_tool
from tests.helpers.toolhub_package_app import TOOLS, PackageScene, package_scene

pytestmark = pytest.mark.unit

NOW = utcnow()
REVOKED = {
    "status": "revoked",
    "revoked_reason": "vulnerability",
    "revoked_note": "依赖的库有漏洞",
    "revoked_at": NOW,
}


@pytest.fixture
async def scene(test_settings: Settings) -> AsyncIterator[PackageScene]:
    async with package_scene(test_settings) as built:
        yield built


async def _package(scene: PackageScene, tool: InstalledToolTable) -> dict[str, Any]:
    response = await scene.admin.client.get(f"{TOOLS}/{tool.id}/package")
    assert response.status_code == HTTPStatus.OK, response.text
    body: dict[str, Any] = response.json()
    return body


async def _summary(scene: PackageScene, tool: InstalledToolTable) -> dict[str, Any]:
    """ToolOut.package；切换到当前版本原样返回工具，拿它来看。"""
    package = next(row for row in scene.memory.package_versions.values() if row.tool_id == tool.id)
    body = {"version": tool.package_version, "permissions_sha256": package.permissions_sha256}
    url = f"{TOOLS}/{tool.id}/package/activate"
    response = await scene.admin.client.post(url, json=body)
    assert response.status_code == HTTPStatus.OK, response.text
    summary: dict[str, Any] = response.json()["package"]
    return summary


async def test_the_installed_version(scene: PackageScene) -> None:
    package = function_package(
        "1.1.0",
        homepage="https://example.com/text-tools",
        operations=[operation("publish", side_effect=True), operation("count_words")],
        permissions={"network": ["b.example.com", "a.example.com"]},
        runtime={"base": "python-3.13", "requires": ["httpx>=0.27"]},
        config=config_schema(),
    )
    scene.publish(package)
    scene.harness.iam.settings.toolhub_store_web_url = "https://store.example.com/"
    tool = scene.seed(package, installed_at=NOW).tool

    out = await _package(scene, tool)

    versions = out.pop("versions")
    assert out == {
        "package_id": FUNCTION_PACKAGE,
        "type": "function",
        "display_name": "文本工具",
        "summary": "统计字数、拆分段落",
        "license": "Apache-2.0",
        "homepage": "https://example.com/text-tools",
        "publisher": {"name": PUBLISHER, "display_name": PUBLISHER_DISPLAY_NAME},
        "version": "1.1.0",
        "risk": "L2",
        "permissions": {
            "network": ["a.example.com", "b.example.com"],
            "subprocess": False,
            "limits": {"timeout_seconds": 30, "memory_mb": 256},
            "actions": [
                {"name": "count_words", "side_effect": False},
                {"name": "publish", "side_effect": True},
            ],
            "secrets": ["api_key"],
            "runtime": ["httpx>=0.27"],
        },
        "permissions_sha256": package.permissions_sha256,
        "upgrades": [],
        "web_url": f"https://store.example.com/packages/{FUNCTION_PACKAGE}",
    }
    (item,) = versions
    assert (item["version"], item["status"], item["changes"], item["revocation"]) == (
        "1.1.0",
        "current",
        None,
        None,
    )
    assert item["installed_by"] == ADMIN_ID


async def test_kept_versions_show_what_would_change(scene: PackageScene) -> None:
    old = function_package("1.0.0", permissions={"network": ["old.example.com"]})
    revoked = function_package("1.1.0")
    current = function_package("1.2.0")
    scene.publish(old, revoked, current)
    scene.memory.add_catalog(revoked.version_row(**REVOKED))
    tool = scene.seed(current, installed_at=NOW - timedelta(days=2)).tool
    scene.keep(tool, old, installed_at=NOW - timedelta(days=1))
    scene.keep(
        tool,
        revoked,
        status=PackageVersionStatus.REVOKED,
        installed_at=NOW - timedelta(days=3),
    )

    versions = (await _package(scene, tool))["versions"]

    assert [(item["version"], item["status"]) for item in versions] == [
        ("1.0.0", "retained"),
        ("1.2.0", "current"),
        ("1.1.0", "revoked"),
    ]
    first, _, last = versions
    assert (first["risk"], first["permissions_sha256"]) == ("L1", old.permissions_sha256)
    assert (first["changes"]["base_version"], first["changes"]["expanded"]) == ("1.2.0", True)
    assert ("network", "added", "old.example.com") in [
        (change["kind"], change["change"], change["name"]) for change in first["changes"]["changes"]
    ]
    assert last["changes"]["changes"] == []
    assert last["revocation"]["reason"] == "vulnerability"
    assert last["revocation"]["note"] == "依赖的库有漏洞"


async def test_higher_published_versions(scene: PackageScene) -> None:
    """高的在前，预发布版也列；撤回、吊销的和更低的不列。"""
    versions = ["1.0.0", "1.1.0", "1.2.0", "1.10.0-rc.1", "1.10.0", "1.9.0", "2.0.0"]
    packages = {item: function_package(item) for item in versions}
    scene.publish(*packages.values())
    scene.memory.add_catalog(packages["1.9.0"].version_row(status="withdrawn"))
    scene.memory.add_catalog(packages["2.0.0"].version_row(**REVOKED))
    tool = scene.seed(packages["1.1.0"]).tool

    upgrades = (await _package(scene, tool))["upgrades"]

    assert [(item["version"], item["prerelease"]) for item in upgrades] == [
        ("1.10.0", False),
        ("1.10.0-rc.1", True),
        ("1.2.0", False),
    ]
    assert upgrades[0].keys() == {"version", "status", "prerelease", "risk", "published_at"}
    assert {item["status"] for item in upgrades} == {"published"}


async def test_a_package_that_left_the_catalog(scene: PackageScene) -> None:
    tool = scene.seed(skill_package()).tool
    out = await _package(scene, tool)
    assert (out["type"], out["publisher"], out["upgrades"], out["web_url"]) == (
        "skill",
        None,
        [],
        None,
    )
    summary = await _summary(scene, tool)
    assert (summary["latest_version"], summary["withdrawn"], summary["revocation"]) == (
        None,
        False,
        None,
    )


async def test_reading_needs_only_the_read_permission(scene: PackageScene) -> None:
    tool = scene.seed(function_package()).tool
    reader = await scene.harness.iam.login_as("reader", permissions=("tool.read",))
    stranger = await scene.harness.iam.login_as("stranger")
    url = f"{TOOLS}/{tool.id}/package"
    assert (await reader.client.get(url)).status_code == HTTPStatus.OK
    assert (await stranger.client.get(url)).status_code == HTTPStatus.FORBIDDEN


async def test_other_tools_are_refused(scene: PackageScene) -> None:
    manual = make_tool()
    scene.memory.add_tool(manual)
    client = scene.admin.client
    missing = await client.get(f"{TOOLS}/tool_missing/package")
    refused = await client.get(f"{TOOLS}/{manual.id}/package")
    assert (missing.status_code, missing.json()["code"]) == (404, "TOOL_NOT_FOUND")
    assert (refused.status_code, refused.json()["code"]) == (409, "TOOL_TYPE_MISMATCH")


# ---------------------------------------------------------------- ToolOut.package


@pytest.mark.parametrize(
    ("installed", "latest"),
    [("1.0.0", "1.1.0"), ("1.1.0", None), ("1.2.0-rc.1", None), ("1.1.0-rc.1", "1.1.0")],
)
async def test_the_latest_version_is_a_higher_release(
    scene: PackageScene, installed: str, latest: str | None
) -> None:
    """目录里最新的正式版是 1.1.0，更高的 1.2.0-rc.1 是预发布版，不在这里提示。"""
    versions = {item: function_package(item) for item in ("1.0.0", "1.1.0", "1.2.0-rc.1")}
    scene.publish(*versions.values())
    tool = scene.seed(versions.get(installed) or function_package(installed)).tool
    assert (await _summary(scene, tool))["latest_version"] == latest


async def test_no_newer_version_is_shown_without_a_store(scene: PackageScene) -> None:
    """没启用仓库时升级不了：目录里留着更高的版本也不提示。"""
    old = function_package("1.0.0")
    scene.publish(old, function_package("1.1.0"))
    tool = scene.seed(old).tool
    assert (await _summary(scene, tool))["latest_version"] == "1.1.0"

    scene.disable_store()

    assert (await _summary(scene, tool))["latest_version"] is None


async def test_withdrawn_and_revoked(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)
    tool = scene.seed(package).tool

    scene.memory.add_catalog(package.version_row(status="withdrawn"))
    withdrawn = await _summary(scene, tool)
    scene.memory.add_catalog(package.version_row(**REVOKED))
    revoked = await _summary(scene, tool)

    assert (withdrawn["withdrawn"], withdrawn["revocation"]) == (True, None)
    assert revoked["withdrawn"] is False
    assert (revoked["revocation"]["reason"], revoked["revocation"]["note"]) == (
        "vulnerability",
        "依赖的库有漏洞",
    )
