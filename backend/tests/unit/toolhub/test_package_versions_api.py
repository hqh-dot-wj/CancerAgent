"""升级和切换版本（不连数据库，docs/design/store-v1.md 7.3、7.4、14.2）。

- 换版本以后：清单、超时上限、配置、操作一起换，引用已去掉的操作的绑定还在，操作标成已移除；
- 升级的检查、权限确认同安装，失败时原来的版本照旧；切换只看保留着的版本，仓库关了也能用；
- 被吊销的版本切不过去；吊销以后换到别的版本，工具变成停用；
- 超出保留数的旧版本连制品一起删，先删更早装的，升级前正在用的那个最后删。

真实的事务和并发在 tests/integration/test_toolhub_package_versions_pg.py。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.core.utils import utcnow
from app.toolhub.enums import CredentialMode, PackageVersionStatus, ToolStatus
from app.toolhub.packages.ports import ArchiveUnavailableError, StoreUnreachableError
from app.toolhub.tables import InstalledToolTable
from tests.helpers.agentpkg import (
    FUNCTION_PACKAGE,
    SamplePackage,
    flip_byte,
    function_package,
    operation,
    script,
    skill_package,
    sync_state,
)
from tests.helpers.toolhub_admin_seed import make_binding, make_link, make_tool
from tests.helpers.toolhub_package_app import TOOLS, PackageScene, package_scene

pytestmark = pytest.mark.unit

UPGRADE = "toolhub.package.upgrade"
ACTIVATE = "toolhub.package.activate"
NOW = utcnow()


@pytest.fixture
async def scene(test_settings: Settings) -> AsyncIterator[PackageScene]:
    async with package_scene(test_settings) as built:
        yield built


def _state(scene: PackageScene, tool: InstalledToolTable) -> tuple[object, ...]:
    """换版本会动到的东西；失败的请求前后要一样。"""
    operations = {
        name: (row.review_status, row.current_hash, row.side_effect)
        for name, row in scene.operations(tool.id).items()
    }
    return (
        tool.package_version,
        tool.version,
        tool.status,
        scene.versions(tool.id),
        operations,
        dict(scene.ports.archives.objects),
        list(scene.memory.events),
    )


def _limits(seconds: int) -> dict[str, Any]:
    return {"limits": {"timeoutSeconds": seconds}}


# ---------------------------------------------------------------- 升级


async def test_upgrading_switches_every_part_of_the_tool(scene: PackageScene) -> None:
    old = function_package("1.0.0")
    new = function_package(
        "1.1.0",
        operations=[operation("count_words"), operation("publish", side_effect=True)],
        permissions={"network": ["api.example.com"]},
    )
    scene.publish(old, new)
    tool = scene.seed(old).tool

    response = await scene.upgrade(tool.id, new)

    assert response.status_code == HTTPStatus.OK, response.text
    out = response.json()
    assert response.headers["ETag"] == out["etag"]
    assert (out["status"], out["package"]["version"], out["package"]["risk"]) == (
        "enabled",
        "1.1.0",
        "L2",
    )
    assert out["package"]["latest_version"] is None
    assert (tool.package_version, tool.sha256, tool.manifest) == (
        "1.1.0",
        new.sha256,
        new.manifest,
    )
    assert tool.version == 2
    assert scene.versions(tool.id) == {"1.0.0": "retained", "1.1.0": "current"}
    assert sorted(scene.ports.archives.objects.values()) == sorted([old.data, new.data])


async def test_the_upgrade_is_recorded_with_what_changed(scene: PackageScene) -> None:
    old = function_package("1.0.0", operations=[operation("count_words"), operation("split")])
    new = function_package(
        "1.1.0",
        operations=[operation("count_words", side_effect=True), operation("publish")],
        permissions={"network": ["api.example.com"]},
    )
    scene.publish(old, new)
    tool = scene.seed(old).tool

    await scene.upgrade(tool.id, new)

    (audit,) = scene.successes(UPGRADE)
    assert (audit.resource_id, audit.resource_name) == (tool.id, tool.name)
    summary = dict(audit.summary)
    permissions = summary.pop("permissions")
    assert summary == {
        "package_id": FUNCTION_PACKAGE,
        "version": "1.1.0",
        "risk": "L2",
        "sha256": new.sha256,
        "previous_version": "1.0.0",
        "operations": {"added": ["publish"], "changed": ["count_words"], "removed": ["split"]},
    }
    assert permissions["expanded"] is True
    assert [(item["kind"], item["change"], item["name"]) for item in permissions["changes"]] == [
        ("risk", "changed", None),
        ("network", "added", "api.example.com"),
        ("action", "changed", "count_words"),
        ("action", "added", "publish"),
        ("action", "removed", "split"),
    ]
    assert scene.memory.events == [
        ("toolhub.tool.changed", {"tool_id": tool.id, "status": "enabled", "version": 2}),
        (
            "toolhub.operations.changed",
            {
                "tool_id": tool.id,
                "operations": [
                    {"name": "publish", "review_status": "approved"},
                    {"name": "count_words", "review_status": "approved"},
                    {"name": "split", "review_status": "removed"},
                ],
            },
        ),
    ]


async def test_operations_follow_the_new_manifest(scene: PackageScene) -> None:
    """去掉的操作行还在，标成已移除，绑定不动；切回去又恢复。"""
    old = function_package("1.0.0", operations=[operation("count_words"), operation("split")])
    new = function_package(
        "1.1.0", operations=[operation("count_words", side_effect=True, description="新的说明")]
    )
    scene.publish(old, new)
    tool = scene.seed(old).tool
    binding = make_binding(tool, uuid.uuid4(), "text")
    scene.memory.add_binding(binding, make_link(binding, "split", "split"))

    await scene.upgrade(tool.id, new)

    rows = scene.operations(tool.id)
    changed = rows["count_words"]
    assert (changed.review_status, changed.side_effect) == ("approved", True)
    assert changed.current_definition["description"] == "新的说明"
    assert changed.approved_definition == changed.current_definition
    assert changed.approved_by == scene.admin.user.id
    assert rows["split"].review_status == "removed"
    assert scene.memory.binding_links(binding.id) == {"split": "split"}

    await scene.activate(tool.id, old)

    rows = scene.operations(tool.id)
    assert {name: row.review_status for name, row in rows.items()} == {
        "count_words": "approved",
        "split": "approved",
    }
    assert rows["count_words"].side_effect is False


async def test_scripts_follow_the_new_manifest(scene: PackageScene) -> None:
    old = skill_package("1.0.0", scripts=[script("check_video")])
    new = skill_package("1.1.0", scripts=[script("publish", side_effect=True)])
    scene.publish(old, new)
    tool = scene.seed(old).tool

    assert (await scene.upgrade(tool.id, new)).status_code == HTTPStatus.OK

    rows = scene.operations(tool.id)
    assert {name: row.review_status for name, row in rows.items()} == {
        "check_video": "removed",
        "publish": "approved",
    }


@pytest.mark.parametrize(
    ("before", "limit", "after"),
    [(20_000, 45, 20_000), (45_000, 30, 30_000), (30_000, 60, 30_000)],
    ids=["kept", "lowered", "not-raised"],
)
async def test_the_timeout_stays_within_the_new_limit(
    scene: PackageScene, before: int, limit: int, after: int
) -> None:
    old = function_package("1.0.0", permissions=_limits(50))
    new = function_package("1.1.0", permissions=_limits(limit))
    scene.publish(old, new)
    tool = scene.seed(old, timeout_ms=before).tool

    out = (await scene.upgrade(tool.id, new)).json()

    assert (out["timeout_ms"], tool.timeout_ms) == (after, after)


@pytest.mark.parametrize("status", [ToolStatus.ENABLED, ToolStatus.DISABLED])
async def test_the_status_is_kept(scene: PackageScene, status: ToolStatus) -> None:
    old, new = function_package("1.0.0"), function_package("1.1.0")
    scene.publish(old, new)
    tool = scene.seed(old, status=status.value).tool
    assert (await scene.upgrade(tool.id, new)).json()["status"] == status


async def test_upgrading_a_revoked_tool_leaves_it_disabled(scene: PackageScene) -> None:
    """换到没被吊销的版本以后由管理员启用；被吊销的那个版本还是吊销的。"""
    old, new = function_package("1.0.0"), function_package("1.1.0")
    scene.publish(old, new)
    installed = scene.seed(old, status=ToolStatus.REVOKED.value)
    installed.version.status = PackageVersionStatus.REVOKED.value

    out = (await scene.upgrade(installed.tool.id, new)).json()

    assert out["status"] == "disabled"
    assert scene.versions(installed.tool.id) == {"1.0.0": "revoked", "1.1.0": "current"}


@pytest.mark.parametrize("target", ["1.0.0", "1.1.0", "1.1.0-rc.1"])
async def test_only_higher_versions(scene: PackageScene, target: str) -> None:
    current = function_package("1.1.0")
    package = current if target == "1.1.0" else function_package(target)
    scene.publish(*{current.version: current, package.version: package}.values())
    tool = scene.seed(current).tool
    before = _state(scene, tool)

    response = await scene.upgrade(tool.id, package)

    assert (response.status_code, response.json()["code"]) == (409, "PACKAGE_VERSION_NOT_NEWER")
    assert response.json()["detail"] == "当前版本是 1.1.0"
    assert _state(scene, tool) == before
    assert scene.failures() == [(UPGRADE, "PACKAGE_VERSION_NOT_NEWER")]


async def test_a_prerelease_can_be_chosen_and_then_replaced(scene: PackageScene) -> None:
    versions = [function_package(item) for item in ("1.0.0", "1.1.0-rc.1", "1.1.0")]
    scene.publish(*versions)
    tool = scene.seed(versions[0]).tool
    for package in versions[1:]:
        response = await scene.upgrade(tool.id, package)
        assert response.status_code == HTTPStatus.OK, response.text
    assert tool.package_version == "1.1.0"


@pytest.mark.parametrize(
    ("columns", "code"),
    [
        ({"status": "withdrawn"}, "PACKAGE_NOT_INSTALLABLE"),
        ({"platform": ">=2"}, "PACKAGE_INCOMPATIBLE"),
        ({"risk": "L3"}, "PACKAGE_ISOLATION_UNAVAILABLE"),
        ({"runtime": ["pandas>=2"]}, "PACKAGE_RUNTIME_UNAVAILABLE"),
    ],
)
async def test_versions_that_cannot_be_upgraded_to(
    scene: PackageScene, columns: dict[str, Any], code: str
) -> None:
    old, new = function_package("1.0.0"), function_package("1.1.0")
    scene.publish(old, new)
    scene.memory.add_catalog(new.version_row(**columns))
    tool = scene.seed(old).tool
    before = _state(scene, tool)

    response = await scene.upgrade(tool.id, new)

    assert (response.status_code, response.json()["code"]) == (409, code)
    assert _state(scene, tool) == before
    assert scene.ports.store.fetched == []


async def test_nothing_changes_when_the_package_is_refused(scene: PackageScene) -> None:
    """下载不了、被改过、权限和确认的不一样：原来的版本照旧。"""
    old = function_package("1.0.0")
    new = function_package("1.1.0", permissions={"network": ["api.example.com"]})
    scene.publish(old, new)
    tool = scene.seed(old).tool
    before = _state(scene, tool)

    changed = await scene.upgrade(tool.id, new, permissions_sha256=old.permissions_sha256)
    scene.ports.store.targets[new.target_path] = flip_byte(new.data)
    tampered = await scene.upgrade(tool.id, new)
    scene.ports.store.failure = StoreUnreachableError("超时")
    unreachable = await scene.upgrade(tool.id, new)

    assert [item.json()["code"] for item in (changed, tampered, unreachable)] == [
        "PERMISSIONS_CHANGED",
        "PACKAGE_VERIFICATION_FAILED",
        "STORE_UNREACHABLE",
    ]
    assert _state(scene, tool) == before
    assert [code for _, code in scene.failures()] == [
        "PERMISSIONS_CHANGED",
        "PACKAGE_VERIFICATION_FAILED",
        "STORE_UNREACHABLE",
    ]


async def test_a_catalog_digest_that_does_not_fit_the_archive(scene: PackageScene) -> None:
    """升级也一样：照目录确认了，目录和包对不上时报的是不一致，不让人反复确认。"""
    old, new = function_package("1.0.0"), function_package("1.1.0")
    listed = function_package("1.1.0", permissions={"network": ["api.example.com"]})
    scene.publish(old, new)
    scene.memory.add_catalog(new.version_row(permissions_sha256=listed.permissions_sha256))
    tool = scene.seed(old).tool
    before = _state(scene, tool)

    response = await scene.upgrade(tool.id, new, permissions_sha256=listed.permissions_sha256)

    assert (response.status_code, response.json()["code"]) == (409, "PACKAGE_MANIFEST_MISMATCH")
    assert _state(scene, tool) == before


async def test_a_package_cannot_change_its_type(scene: PackageScene) -> None:
    """目录和包都说是技能，装着的是函数。"""
    old = function_package("1.0.0")
    new = skill_package("1.1.0", package_id=FUNCTION_PACKAGE)
    scene.publish(old, new, type="skill")
    tool = scene.seed(old).tool
    before = _state(scene, tool)

    response = await scene.upgrade(tool.id, new)

    assert (response.status_code, response.json()["code"]) == (409, "PACKAGE_MANIFEST_MISMATCH")
    assert response.json()["detail"] == "type：包里是 skill，已安装的是 function"
    assert _state(scene, tool) == before


async def test_a_failed_archive_write_keeps_the_old_version(scene: PackageScene) -> None:
    old, new = function_package("1.0.0"), function_package("1.1.0")
    scene.publish(old, new)
    tool = scene.seed(old).tool
    before = _state(scene, tool)
    scene.ports.archives.save_failure = ArchiveUnavailableError("save_failed")

    response = await scene.upgrade(tool.id, new)

    assert (response.status_code, response.json()["code"]) == (503, "PACKAGE_ARCHIVE_NOT_SAVED")
    assert _state(scene, tool) == before


async def test_upgraded_by_someone_else_while_downloading(scene: PackageScene) -> None:
    old, new = function_package("1.0.0"), function_package("1.1.0")
    scene.publish(old, new)
    tool = scene.seed(old).tool

    async def upgrade_first() -> None:
        scene.ports.store.on_fetch = None
        assert (await scene.upgrade(tool.id, new)).status_code == HTTPStatus.OK

    scene.ports.store.on_fetch = upgrade_first
    response = await scene.upgrade(tool.id, new)

    assert (response.status_code, response.json()["code"]) == (409, "PACKAGE_VERSION_NOT_NEWER")
    assert scene.versions(tool.id) == {"1.0.0": "retained", "1.1.0": "current"}
    assert len(scene.ports.archives.objects) == 2


async def test_uninstalled_while_downloading(scene: PackageScene) -> None:
    old, new = function_package("1.0.0"), function_package("1.1.0")
    scene.publish(old, new)
    tool = scene.seed(old).tool

    async def uninstall() -> None:
        del scene.memory.tools[tool.id]

    scene.ports.store.on_fetch = uninstall
    response = await scene.upgrade(tool.id, new)

    assert (response.status_code, response.json()["code"]) == (404, "TOOL_NOT_FOUND")
    assert len(scene.ports.archives.objects) == 1


# ---------------------------------------------------------------- 保留的版本


def _with_history(
    scene: PackageScene, *versions: str, current: str | None = None
) -> InstalledToolTable:
    """按装的先后保留着这些版本，一天一个；没有写明 current 时，最后装的是当前版本。"""
    now = current or versions[-1]
    installed_at = {
        version: NOW - timedelta(days=age) for age, version in enumerate(reversed(versions))
    }
    tool = scene.seed(function_package(now), installed_at=installed_at.pop(now)).tool
    for version, at in installed_at.items():
        scene.keep(tool, function_package(version), installed_at=at)
    return tool


async def test_the_oldest_versions_make_room(scene: PackageScene) -> None:
    """一共保留 3 个，含当前的；制品一起删。"""
    scene.harness.iam.settings.toolhub_package_versions_kept = 3
    tool = _with_history(scene, "1.0.0", "1.1.0", "1.2.0")
    new = function_package("1.3.0")
    scene.publish(new)

    assert (await scene.upgrade(tool.id, new)).status_code == HTTPStatus.OK

    assert scene.versions(tool.id) == {
        "1.1.0": "retained",
        "1.2.0": "retained",
        "1.3.0": "current",
    }
    kept = {row.object_key for row in scene.memory.package_versions.values()}
    assert set(scene.ports.archives.objects) == kept


@pytest.mark.parametrize(
    ("limit", "left"),
    [(3, {"1.0.0", "1.2.0", "1.3.0"}), (2, {"1.0.0", "1.3.0"}), (1, {"1.3.0"})],
)
async def test_the_version_just_in_use_goes_last(
    scene: PackageScene, limit: int, left: set[str]
) -> None:
    """切回了最早装的 1.0.0 再升级：升级后出了问题要能马上切回去，先删别的。"""
    scene.harness.iam.settings.toolhub_package_versions_kept = limit
    tool = _with_history(scene, "1.0.0", "1.1.0", "1.2.0", current="1.0.0")
    new = function_package("1.3.0")
    scene.publish(new)

    assert (await scene.upgrade(tool.id, new)).status_code == HTTPStatus.OK

    assert set(scene.versions(tool.id)) == left
    assert len(scene.ports.archives.objects) == limit
    back = await scene.activate(tool.id, function_package("1.0.0"))
    assert back.status_code == (HTTPStatus.OK if "1.0.0" in left else HTTPStatus.NOT_FOUND)


async def test_a_revoked_version_is_not_kept_back(scene: PackageScene) -> None:
    """正在用的版本被吊销了：切不回去，不为留它而删掉还能切的。"""
    scene.harness.iam.settings.toolhub_package_versions_kept = 3
    tool = _with_history(scene, "1.0.0", "1.1.0", "1.2.0", current="1.0.0")
    (row,) = [item for item in scene.memory.package_versions.values() if item.version == "1.0.0"]
    row.status, tool.status = PackageVersionStatus.REVOKED.value, ToolStatus.REVOKED.value
    new = function_package("1.3.0")
    scene.publish(new)

    assert (await scene.upgrade(tool.id, new)).status_code == HTTPStatus.OK

    assert set(scene.versions(tool.id)) == {"1.1.0", "1.2.0", "1.3.0"}


async def test_lowering_the_limit_drops_several_at_once(scene: PackageScene) -> None:
    scene.harness.iam.settings.toolhub_package_versions_kept = 1
    tool = _with_history(scene, "1.0.0", "1.1.0", "1.2.0")
    new = function_package("1.3.0")
    scene.publish(new)
    await scene.upgrade(tool.id, new)
    assert scene.versions(tool.id) == {"1.3.0": "current"}
    assert list(scene.ports.archives.objects.values()) == [new.data]


async def test_an_archive_that_cannot_be_deleted_is_only_logged(
    scene: PackageScene, caplog: pytest.LogCaptureFixture
) -> None:
    scene.harness.iam.settings.toolhub_package_versions_kept = 1
    tool = _with_history(scene, "1.0.0")
    new = function_package("1.1.0")
    scene.publish(new)
    scene.ports.archives.delete_failure = ArchiveUnavailableError("delete_failed")

    response = await scene.upgrade(tool.id, new)

    assert response.status_code == HTTPStatus.OK, response.text
    assert (tool.package_version, scene.versions(tool.id)) == ("1.1.0", {"1.1.0": "current"})
    (current,) = scene.memory.package_versions.values()
    (left,) = scene.ports.archives.objects.keys() - {current.object_key}
    assert f"toolhub.package.archive_cleanup_failed: {left}" in caplog.messages


async def test_upgrading_to_a_version_that_is_still_kept(scene: PackageScene) -> None:
    """装过 1.1.0 又切回 1.0.0：再升上去用原来的那一行，不多出一个版本。"""
    old, new = function_package("1.0.0"), function_package("1.1.0")
    scene.publish(old, new)
    tool = scene.seed(old).tool
    row = scene.keep(tool, new, installed_at=NOW - timedelta(days=3))

    response = await scene.upgrade(tool.id, new)

    assert response.status_code == HTTPStatus.OK, response.text
    assert scene.versions(tool.id) == {"1.0.0": "retained", "1.1.0": "current"}
    assert (row.status, row.installed_at) == ("current", NOW - timedelta(days=3))


async def test_a_kept_version_with_other_content(scene: PackageScene) -> None:
    """版本发布以后内容不会变：和当时装的不一样，就不能装。"""
    old, kept = function_package("1.0.0"), function_package("1.1.0")
    served = function_package("1.1.0", summary="内容不同的同一个版本")
    scene.publish(old, served)
    tool = scene.seed(old).tool
    scene.keep(tool, kept)
    before = _state(scene, tool)

    response = await scene.upgrade(tool.id, served)

    assert (response.status_code, response.json()["code"]) == (409, "PACKAGE_VERIFICATION_FAILED")
    assert _state(scene, tool) == before


# ---------------------------------------------------------------- 切换


async def test_switching_back_needs_neither_store_nor_fresh_catalog(scene: PackageScene) -> None:
    old, new = function_package("1.0.0", permissions=_limits(20)), function_package("1.1.0")
    tool = scene.seed(new, timeout_ms=25_000).tool
    scene.keep(tool, old)
    scene.memory.sync_state = sync_state(expires_at=NOW - timedelta(days=1))
    scene.disable_store()

    response = await scene.activate(tool.id, old)

    assert response.status_code == HTTPStatus.OK, response.text
    out = response.json()
    assert (out["package"]["version"], out["timeout_ms"]) == ("1.0.0", 20_000)
    assert response.headers["ETag"] == out["etag"]
    assert (tool.package_version, tool.sha256, tool.manifest) == (
        "1.0.0",
        old.sha256,
        old.manifest,
    )
    assert scene.versions(tool.id) == {"1.0.0": "current", "1.1.0": "retained"}
    (audit,) = scene.successes(ACTIVATE)
    assert (audit.summary["previous_version"], audit.summary["version"]) == ("1.1.0", "1.0.0")
    assert scene.memory.topics() == ["toolhub.tool.changed"]


async def test_the_current_version_is_returned_as_is(scene: PackageScene) -> None:
    package = function_package()
    tool = scene.seed(package).tool
    before = _state(scene, tool)
    response = await scene.activate(tool.id, package, permissions_sha256="0" * 64)
    assert response.status_code == HTTPStatus.OK, response.text
    assert response.json()["package"]["version"] == "1.0.0"
    assert _state(scene, tool) == before
    assert scene.harness.audit.all_rows() == []


async def test_a_version_that_is_not_kept(scene: PackageScene) -> None:
    tool = scene.seed(function_package("1.1.0")).tool
    response = await scene.activate(tool.id, function_package("1.0.0"))
    assert (response.status_code, response.json()["code"]) == (404, "PACKAGE_VERSION_NOT_FOUND")


@pytest.mark.parametrize("known_to", ["row", "catalog"])
async def test_revoked_versions_cannot_be_switched_to(scene: PackageScene, known_to: str) -> None:
    """同步先写目录，再改已装的版本：两处有一处说吊销了就不行。"""
    old, new = function_package("1.0.0"), function_package("1.1.0")
    tool = scene.seed(new).tool
    row = scene.keep(tool, old)
    if known_to == "row":
        row.status = PackageVersionStatus.REVOKED.value
    else:
        listed = old.version_row(
            status="revoked", revoked_reason="vulnerability", revoked_note="", revoked_at=NOW
        )
        scene.memory.add_catalog(listed)
    before = _state(scene, tool)

    response = await scene.activate(tool.id, old)

    assert (response.status_code, response.json()["code"]) == (409, "PACKAGE_VERSION_REVOKED")
    assert _state(scene, tool) == before
    assert scene.failures() == [(ACTIVATE, "PACKAGE_VERSION_REVOKED")]


async def test_a_withdrawn_version_can_still_be_switched_to(scene: PackageScene) -> None:
    """撤回只是不能新装。"""
    old, new = function_package("1.0.0"), function_package("1.1.0")
    tool = scene.seed(new).tool
    scene.keep(tool, old)
    scene.memory.add_catalog(old.version_row(status="withdrawn"))
    response = await scene.activate(tool.id, old)
    assert response.status_code == HTTPStatus.OK, response.text
    assert response.json()["package"]["withdrawn"] is True


async def test_leaving_a_revoked_version_disables_the_tool(scene: PackageScene) -> None:
    old, bad = function_package("1.0.0"), function_package("1.1.0")
    installed = scene.seed(bad, status=ToolStatus.REVOKED.value)
    installed.version.status = PackageVersionStatus.REVOKED.value
    scene.keep(installed.tool, old)

    out = (await scene.activate(installed.tool.id, old)).json()

    assert out["status"] == "disabled"
    assert scene.versions(installed.tool.id) == {"1.0.0": "current", "1.1.0": "revoked"}


async def test_switching_needs_the_permissions_to_be_confirmed(scene: PackageScene) -> None:
    old = function_package("1.0.0", permissions={"network": ["api.example.com"]})
    new = function_package("1.1.0")
    tool = scene.seed(new).tool
    scene.keep(tool, old)
    before = _state(scene, tool)

    response = await scene.activate(tool.id, old, permissions_sha256=new.permissions_sha256)

    assert (response.status_code, response.json()["code"]) == (409, "PERMISSIONS_CHANGED")
    assert _state(scene, tool) == before


async def test_a_version_without_its_archive_is_not_switched_to(scene: PackageScene) -> None:
    """切过去也执行不了，宁可留在能用的版本上。"""
    old, new = function_package("1.0.0"), function_package("1.1.0")
    tool = scene.seed(new).tool
    row = scene.keep(tool, old)
    scene.ports.archives.objects[row.object_key] = flip_byte(old.data)
    before = _state(scene, tool)

    response = await scene.activate(tool.id, old)

    assert (response.status_code, response.json()["code"]) == (503, "PACKAGE_ARCHIVE_UNAVAILABLE")
    assert _state(scene, tool) == before


# ---------------------------------------------------------------- 不是从仓库装的


@pytest.mark.parametrize("action", ["upgrade", "activate"])
async def test_other_tools_are_refused(scene: PackageScene, action: str) -> None:
    package = function_package()
    manual = make_tool()
    scene.memory.add_tool(manual)
    client = scene.admin.client
    body = package.change_body()

    missing = await client.post(f"{TOOLS}/tool_missing/package/{action}", json=body)
    refused = await client.post(f"{TOOLS}/{manual.id}/package/{action}", json=body)

    assert (missing.status_code, missing.json()["code"]) == (404, "TOOL_NOT_FOUND")
    assert (refused.status_code, refused.json()["code"]) == (409, "TOOL_TYPE_MISMATCH")


async def test_per_binding_tools_keep_their_mode(scene: PackageScene) -> None:
    old, new = function_package("1.0.0"), function_package("1.1.0")
    scene.publish(old, new)
    tool = scene.seed(old, credential_mode=CredentialMode.PER_BINDING.value).tool
    out = (await scene.upgrade(tool.id, new)).json()
    assert (out["credential_mode"], out["package"]["config"]) == ("per_binding", None)


def test_sample_versions_differ_only_in_the_version() -> None:
    """上面的用例靠这一点：两个版本的权限摘要相同，制品不同。"""
    old, new = function_package("1.0.0"), function_package("1.1.0")
    assert isinstance(old, SamplePackage)
    assert old.permissions_sha256 == new.permissions_sha256
    assert old.sha256 != new.sha256
