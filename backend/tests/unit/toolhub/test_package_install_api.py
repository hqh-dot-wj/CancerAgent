"""POST /tools/install（不连数据库，docs/design/store-v1.md 7.2、14.2）。

- 装上以后：工具默认停用，版本、操作、全员「使用」、审计、outbox 和制品都写了；
- 内容、清单、权限对不上的，环境不满足的，装不上：库和对象存储都没有写，审计有一条失败；
- 下载期间目录变了、别人先装上了，写库之前能查出来；
- 写制品、写库、提交失败时，刚写的制品被删掉；清理超时后迟到的删除，删不到后来装的；
- 带 Idempotency-Key 的重复请求回放第一次的结果，不再下载。

并发安装、真实的事务在 tests/integration/test_toolhub_package_install_pg.py。
"""

from __future__ import annotations

import asyncio
import io
import threading
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.core.storage import S3StorageClient
from app.core.telemetry import TelemetryManager
from app.core.utils import utcnow
from app.iam.permissions import EVERYONE, ResourceType
from app.toolhub.admin import package_download, package_install, package_storage
from app.toolhub.packages.archives import ObjectArchives
from app.toolhub.packages.ports import (
    ArchiveUnavailableError,
    RuntimeCatalogError,
    StoreUnreachableError,
    TargetInvalidError,
)
from tests.helpers.agentpkg import (
    FUNCTION_PACKAGE,
    SamplePackage,
    build_archive,
    config_schema,
    flip_byte,
    function_package,
    operation,
    skill_package,
    sync_state,
)
from tests.helpers.toolhub_package_app import TOOLS, PackageScene, package_scene

pytestmark = pytest.mark.unit

ACTION = "toolhub.package.install"
WAIT_SECONDS = 5


@pytest.fixture
async def scene(test_settings: Settings) -> AsyncIterator[PackageScene]:
    async with package_scene(test_settings) as built:
        yield built


def _nothing_written(scene: PackageScene) -> bool:
    memory = scene.memory
    written = (memory.tools, memory.operations, memory.package_versions, memory.events)
    return not any(written) and not scene.ports.archives.objects and not scene.harness.audit.rows


async def _refused(
    scene: PackageScene, package: SamplePackage, status: int, code: str, **fields: Any
) -> dict[str, Any]:
    """装不上：什么都没写，失败审计里是这个错误码。"""
    response = await scene.install(package, **fields)
    assert (response.status_code, response.json()["code"]) == (status, code), response.text
    assert _nothing_written(scene)
    body: dict[str, Any] = response.json()
    return body


# ---------------------------------------------------------------- 装上


async def test_a_function_package_is_installed_disabled(scene: PackageScene) -> None:
    package = function_package(
        operations=[operation("count_words"), operation("publish", side_effect=True)],
        permissions={"network": ["api.example.com"], "limits": {"timeoutSeconds": 45}},
        config=config_schema(),
    )
    scene.publish(package)

    response = await scene.install(package)

    assert response.status_code == HTTPStatus.CREATED, response.text
    out = response.json()
    assert response.headers["ETag"] == out["etag"]
    assert (out["type"], out["source"], out["status"]) == ("function", "store", "disabled")
    assert (out["name"], out["description"]) == ("文本工具", "统计字数、拆分段落")
    assert out["timeout_ms"] == 45_000
    assert out["function"] is None
    summary = out["package"]
    assert (summary["package_id"], summary["version"], summary["risk"]) == (
        FUNCTION_PACKAGE,
        "1.0.0",
        "L2",
    )
    assert (summary["latest_version"], summary["withdrawn"], summary["revocation"]) == (
        None,
        False,
        None,
    )
    assert summary["config"]["config_schema"] == config_schema()
    assert summary["config"]["missing"] == ["api_key"]

    tool = scene.memory.tools[out["id"]]
    assert (tool.package_version, tool.sha256) == ("1.0.0", package.sha256)
    assert (tool.manifest, tool.required_config) == (package.manifest, ["api_key"])
    (version,) = scene.memory.package_versions.values()
    assert (version.status, version.risk, version.size) == ("current", "L2", package.size)
    assert (version.permissions, version.permissions_sha256) == (
        package.permissions,
        package.permissions_sha256,
    )
    assert version.installed_by == scene.admin.user.id
    assert scene.ports.archives.objects == {version.object_key: package.data}
    assert version.object_key == f"packages/{FUNCTION_PACKAGE}/1.0.0/{version.id}.agentpkg"


async def test_every_operation_is_approved_with_the_declared_side_effect(
    scene: PackageScene,
) -> None:
    package = function_package(
        operations=[operation("count_words"), operation("publish", side_effect=True)]
    )
    scene.publish(package)

    tool_id = (await scene.install(package)).json()["id"]

    rows = scene.operations(tool_id)
    assert {name: row.side_effect for name, row in rows.items()} == {
        "count_words": False,
        "publish": True,
    }
    for row in rows.values():
        assert (row.review_status, row.enabled, row.approved_by) == (
            "approved",
            True,
            scene.admin.user.id,
        )
        assert row.approved_definition == row.current_definition
        assert row.approved_hash == row.current_hash


async def test_everyone_may_use_it_and_the_install_is_recorded(scene: PackageScene) -> None:
    package = function_package(operations=[operation("publish", side_effect=True)])
    scene.publish(package)

    out = (await scene.install(package)).json()

    grants = await scene.harness.iam.store.list_resource_grants(ResourceType.TOOL, out["id"])
    assert [(grant.subject, grant.level.name) for grant in grants] == [(EVERYONE, "USE")]
    assert scene.memory.events == [
        ("toolhub.tool.changed", {"tool_id": out["id"], "status": "disabled", "version": 1})
    ]
    (audit,) = scene.successes(ACTION)
    assert (audit.resource_type, audit.resource_id, audit.resource_name) == (
        "tool",
        out["id"],
        "文本工具",
    )
    assert audit.summary == {
        "name": "文本工具",
        "type": "function",
        "package_id": FUNCTION_PACKAGE,
        "version": "1.0.0",
        "risk": "L2",
        "sha256": package.sha256,
        "network": [],
        "operations": ["publish"],
        "side_effect_operations": ["publish"],
        "default_grant": {
            "subject_type": EVERYONE.type.value,
            "subject_id": EVERYONE.id,
            "level": int(grants[0].level),
        },
    }
    assert scene.failures() == []


async def test_a_skill_keeps_its_instructions_and_file_list(scene: PackageScene) -> None:
    package = skill_package()
    scene.publish(package)

    out = (await scene.install(package)).json()

    assert (out["type"], out["package"]["risk"]) == ("skill", "L2")
    assert set(scene.operations(out["id"])) == {"check_video", "publish"}
    (version,) = scene.memory.package_versions.values()
    assert version.skill is not None
    assert (version.skill["name"], version.skill["description"]) == (
        "douyin-publisher",
        "发布视频作品时使用",
    )
    assert version.skill["body"].startswith("# 用法")
    assert [item["path"] for item in version.skill["files"]] == [
        "SKILL.md",
        "references/api.md",
        "scripts/check_video.py",
        "scripts/publish.py",
    ]


async def test_a_skill_without_scripts_can_be_installed(scene: PackageScene) -> None:
    package = skill_package(scripts=[])
    scene.publish(package)

    out = (await scene.install(package)).json()

    assert out["package"]["risk"] == "L0"
    assert scene.operations(out["id"]) == {}


async def test_the_name_can_be_given(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)
    assert (await scene.install(package, name="  统计 ")).json()["name"] == "统计"


async def test_the_display_name_is_cut_to_fit(scene: PackageScene) -> None:
    """包的显示名最多 64 个字，工具名最多 50 个。"""
    package = function_package(displayName="长" * 64)
    scene.publish(package)
    assert (await scene.install(package)).json()["name"] == "长" * 50


async def test_a_taken_name_is_refused(scene: PackageScene) -> None:
    first, second = function_package(), function_package(package_id="com.example/other")
    scene.publish(first)
    scene.publish(second)
    assert (await scene.install(first)).status_code == HTTPStatus.CREATED

    response = await scene.install(second)

    assert (response.status_code, response.json()["code"]) == (409, "TOOL_NAME_DUPLICATE")
    assert len(scene.memory.tools) == 1
    assert scene.failures() == [(ACTION, "TOOL_NAME_DUPLICATE")]
    assert (await scene.install(second, name="另一个")).status_code == HTTPStatus.CREATED


async def test_installing_needs_its_own_permission(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)
    manager = await scene.harness.iam.login_as("manager", permissions=("tool.read", "tool.manage"))

    response = await manager.client.post(f"{TOOLS}/install", json=package.install_body())

    assert response.status_code == HTTPStatus.FORBIDDEN
    assert scene.memory.tools == {}
    assert scene.ports.store.fetched == []


# ---------------------------------------------------------------- 目录里就不能装


async def test_a_package_is_installed_only_once(scene: PackageScene) -> None:
    """有更高的版本也不能再装一个，要去升级。"""
    old, new = function_package("1.0.0"), function_package("1.1.0")
    scene.publish(old, new)
    assert (await scene.install(old)).status_code == HTTPStatus.CREATED
    fetched = list(scene.ports.store.fetched)

    for package in (old, new):
        response = await scene.install(package, name="再装一次")
        assert (response.status_code, response.json()["code"]) == (
            409,
            "PACKAGE_ALREADY_INSTALLED",
        )

    assert len(scene.memory.tools) == 1
    assert scene.ports.store.fetched == fetched


@pytest.mark.parametrize(
    ("columns", "code"),
    [
        ({"status": "withdrawn"}, "PACKAGE_NOT_INSTALLABLE"),
        (
            {
                "status": "revoked",
                "revoked_reason": "malicious",
                "revoked_note": "",
                "revoked_at": utcnow(),
            },
            "PACKAGE_NOT_INSTALLABLE",
        ),
        ({"published_at": utcnow() - timedelta(hours=1)}, "PACKAGE_TOO_NEW"),
        ({"platform": ">=2.0"}, "PACKAGE_INCOMPATIBLE"),
        ({"risk": "L3"}, "PACKAGE_ISOLATION_UNAVAILABLE"),
    ],
    ids=["withdrawn", "revoked", "too-new", "incompatible", "l3"],
)
async def test_versions_that_cannot_be_installed(
    scene: PackageScene, columns: dict[str, Any], code: str
) -> None:
    package = function_package()
    scene.publish(package)
    scene.memory.add_catalog(package.version_row(**columns))
    scene.harness.iam.settings.toolhub_store_min_age_hours = 24

    await _refused(scene, package, HTTPStatus.CONFLICT, code)

    assert scene.ports.store.fetched == []
    assert scene.failures() == [(ACTION, code)]


async def test_l3_is_refused_before_anything_else_is_asked(scene: PackageScene) -> None:
    """声明了子进程的包是 L3：不问运行环境，也不下载。"""
    package = function_package(permissions={"subprocess": True})
    scene.publish(package)
    scene.ports.runtimes.failure = RuntimeCatalogError("executor 没有响应")

    body = await _refused(scene, package, HTTPStatus.CONFLICT, "PACKAGE_ISOLATION_UNAVAILABLE")

    assert body["title"] == "风险等级 L3 的包需要更强的隔离，现在不能安装"


@pytest.mark.parametrize("state", [None, sync_state(expires_at=utcnow() - timedelta(minutes=1))])
@pytest.mark.parametrize("listed", [True, False], ids=["listed", "missing"])
async def test_a_stale_catalog_blocks_installs(
    scene: PackageScene, state: Any, listed: bool
) -> None:
    package = function_package()
    if listed:
        scene.publish(package)
    scene.memory.sync_state = state
    await _refused(scene, package, HTTPStatus.CONFLICT, "STORE_INDEX_STALE")


async def test_a_version_that_is_not_listed(scene: PackageScene) -> None:
    scene.publish(function_package("1.0.0"))
    missing = function_package("1.1.0")
    await _refused(scene, missing, HTTPStatus.CONFLICT, "PACKAGE_NOT_INSTALLABLE")


async def test_only_allowed_publishers(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)
    scene.harness.iam.settings.toolhub_store_allowed_publishers = "someone-else"
    await _refused(scene, package, HTTPStatus.CONFLICT, "PACKAGE_NOT_INSTALLABLE")
    scene.harness.iam.settings.toolhub_store_allowed_publishers = "someone-else, example"
    assert (await scene.install(package)).status_code == HTTPStatus.CREATED


async def test_without_a_store_there_is_nothing_to_install(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)
    scene.disable_store()
    await _refused(scene, package, HTTPStatus.NOT_FOUND, "STORE_NOT_ENABLED")
    assert scene.failures() == []


# ---------------------------------------------------------------- 运行环境


async def test_libraries_the_runtime_lacks(scene: PackageScene) -> None:
    """目录里就写着要什么库，不用下载。"""
    package = function_package(
        runtime={"base": "python-3.13", "requires": ["pandas>=2", "httpx>=0.27"]}
    )
    scene.publish(package)

    body = await _refused(scene, package, HTTPStatus.CONFLICT, "PACKAGE_RUNTIME_UNAVAILABLE")

    assert body["detail"] == "没有 pandas"
    assert scene.ports.store.fetched == []


async def test_a_base_the_executor_does_not_have(scene: PackageScene) -> None:
    """目录里没有 base，下载以后按清单再查一遍。"""
    package = function_package()
    scene.publish(package)
    other = scene.ports.runtimes.items[0]
    scene.ports.runtimes.items = (type(other)("python-3.14", "3.14.0", other.distributions),)

    body = await _refused(scene, package, HTTPStatus.CONFLICT, "PACKAGE_RUNTIME_UNAVAILABLE")

    assert body["detail"] == "没有运行环境 python-3.13"


async def test_the_platform_in_the_manifest_counts(scene: PackageScene) -> None:
    """目录里写着支持这个平台，清单里不支持：下载以后按清单再查一遍。"""
    package = function_package(platform=">=2.0")
    scene.publish(package)
    scene.memory.add_catalog(package.version_row(platform=">=1.0,<2"))

    body = await _refused(scene, package, HTTPStatus.CONFLICT, "PACKAGE_INCOMPATIBLE")

    assert body["detail"] == "要求平台 >=2.0，当前是 1.0.0"
    assert scene.failures() == [(ACTION, "PACKAGE_INCOMPATIBLE")]


async def test_the_executor_does_not_answer(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)
    scene.ports.runtimes.failure = RuntimeCatalogError("executor 没有响应")
    await _refused(scene, package, HTTPStatus.SERVICE_UNAVAILABLE, "EXECUTOR_UNAVAILABLE")


# ---------------------------------------------------------------- 内容和清单


async def test_a_tampered_archive_is_refused(scene: PackageScene) -> None:
    """改了一个字节，和目录里登记的 sha256 对不上。同样的请求再来一次，审计照样再记一条。"""
    package = function_package()
    scene.publish(package)
    scene.ports.store.targets[package.target_path] = flip_byte(package.data)

    await _refused(scene, package, HTTPStatus.CONFLICT, "PACKAGE_VERIFICATION_FAILED")
    await _refused(scene, package, HTTPStatus.CONFLICT, "PACKAGE_VERIFICATION_FAILED")

    assert scene.failures() == [(ACTION, "PACKAGE_VERIFICATION_FAILED")] * 2


async def test_a_target_that_fails_verification(scene: PackageScene) -> None:
    """仓库客户端按签名的元数据查过，长度、sha256 不符。"""
    package = function_package()
    scene.publish(package)
    scene.ports.store.failure = TargetInvalidError("内容的 sha256 和元数据不符")
    body = await _refused(scene, package, HTTPStatus.CONFLICT, "PACKAGE_VERIFICATION_FAILED")
    assert body["detail"] == "内容的 sha256 和元数据不符"


async def test_a_listed_but_malformed_package(scene: PackageScene) -> None:
    """签过名、sha256 也对得上，平台自己解包时仍要查一遍。"""
    good = function_package()
    entries = {**good.files, "src/../outside.py": b"VALUE = 1\n"}
    bad = SamplePackage(build_archive(entries), good.manifest, entries)
    scene.publish(bad)

    body = await _refused(scene, bad, HTTPStatus.CONFLICT, "PACKAGE_INVALID")

    assert body["issues"][0].keys() == {"code", "path", "message"}
    assert body["detail"] == body["issues"][0]["message"]
    assert scene.failures() == [(ACTION, "PACKAGE_INVALID")]


@pytest.mark.parametrize(
    ("make", "field"),
    [
        (lambda: function_package(package_id="com.example/other"), "id"),
        (lambda: function_package("1.0.1"), "version"),
        (lambda: skill_package(package_id=FUNCTION_PACKAGE), "type"),
        (lambda: function_package(permissions={"network": ["api.example.com"]}), "风险等级"),
    ],
    ids=["id", "version", "type", "risk"],
)
async def test_a_manifest_that_differs_from_the_catalog(
    scene: PackageScene, make: Callable[[], SamplePackage], field: str
) -> None:
    listed, served = function_package(), make()
    scene.publish(listed)
    row = listed.version_row(sha256=served.sha256, length=served.size)
    scene.memory.add_catalog(row)
    scene.ports.store.targets[listed.target_path] = served.data

    body = await _refused(scene, listed, HTTPStatus.CONFLICT, "PACKAGE_MANIFEST_MISMATCH")

    assert body["detail"].startswith(f"{field}：")
    assert scene.failures() == [(ACTION, "PACKAGE_MANIFEST_MISMATCH")]


async def test_the_confirmed_permissions_must_match(scene: PackageScene) -> None:
    """页面上看到的是另一份权限：不能装，按制品算出来的权限重新确认。"""
    package = function_package(permissions={"network": ["api.example.com"]})
    seen = function_package(permissions={"network": ["other.example.com"]})
    scene.publish(package)

    await _refused(
        scene,
        package,
        HTTPStatus.CONFLICT,
        "PERMISSIONS_CHANGED",
        permissions_sha256=seen.permissions_sha256,
    )

    assert scene.failures() == [(ACTION, "PERMISSIONS_CHANGED")]


async def test_a_catalog_digest_that_does_not_fit_the_archive(scene: PackageScene) -> None:
    """目录里登记的权限和包里的对不上：管理员照目录确认的，再确认多少次都一样，所以报的是目录和包
    不一致，不是「权限有变化，请重新确认」。"""
    package = function_package(permissions={"network": ["api.example.com"]})
    wrong = function_package(permissions={"network": ["other.example.com"]})
    scene.publish(package)
    scene.memory.add_catalog(package.version_row(permissions_sha256=wrong.permissions_sha256))

    body = await _refused(
        scene,
        package,
        HTTPStatus.CONFLICT,
        "PACKAGE_MANIFEST_MISMATCH",
        permissions_sha256=wrong.permissions_sha256,
    )

    assert body["detail"] == "权限：包里的和目录里登记的不一样"
    assert scene.failures() == [(ACTION, "PACKAGE_MANIFEST_MISMATCH")]


# ---------------------------------------------------------------- 下载


async def test_the_store_cannot_be_reached(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)
    scene.ports.store.failure = StoreUnreachableError("https://store.internal.test/ 超时")

    body = await _refused(scene, package, HTTPStatus.BAD_GATEWAY, "STORE_UNREACHABLE")

    assert "store.internal.test" not in str(body)
    assert scene.failures() == [(ACTION, "STORE_UNREACHABLE")]


async def test_a_slow_download_runs_out_of_time(
    scene: PackageScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = function_package()
    scene.publish(package)
    monkeypatch.setattr(package_download, "REQUEST_SECONDS", 0.05)

    async def never() -> None:
        await asyncio.Event().wait()

    scene.ports.store.on_fetch = never
    await _refused(scene, package, HTTPStatus.BAD_GATEWAY, "STORE_UNREACHABLE")


async def test_withdrawn_while_downloading(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)

    async def withdraw() -> None:
        scene.memory.add_catalog(package.version_row(status="withdrawn"))

    scene.ports.store.on_fetch = withdraw
    await _refused(scene, package, HTTPStatus.CONFLICT, "PACKAGE_NOT_INSTALLABLE")


async def test_replaced_in_the_catalog_while_downloading(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)

    async def replace() -> None:
        scene.memory.add_catalog(package.version_row(sha256="0" * 64))

    scene.ports.store.on_fetch = replace
    await _refused(scene, package, HTTPStatus.CONFLICT, "PACKAGE_VERIFICATION_FAILED")


async def test_installed_by_someone_else_while_downloading(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)

    async def install_first() -> None:
        scene.ports.store.on_fetch = None
        assert (await scene.install(package, name="先装的")).status_code == HTTPStatus.CREATED

    scene.ports.store.on_fetch = install_first
    response = await scene.install(package)

    assert (response.status_code, response.json()["code"]) == (409, "PACKAGE_ALREADY_INSTALLED")
    assert [tool.name for tool in scene.memory.tools.values()] == ["先装的"]
    assert len(scene.ports.archives.objects) == 1  # 别人装好的制品还在


# ---------------------------------------------------------------- 写到一半失败


async def test_a_failed_archive_write_leaves_nothing(scene: PackageScene) -> None:
    """东西写进去了才报错的，也删掉。"""
    package = function_package()
    scene.publish(package)
    scene.ports.archives.save_failure = ArchiveUnavailableError("save_failed")
    await _refused(scene, package, HTTPStatus.SERVICE_UNAVAILABLE, "PACKAGE_ARCHIVE_NOT_SAVED")


async def test_a_failure_while_writing_rows_removes_the_archive(
    scene: PackageScene, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = function_package()
    scene.publish(package)

    async def boom(*_: object) -> dict[str, Any]:
        raise RuntimeError("写默认授权时出错")

    monkeypatch.setattr(package_install, "grant_default_use", boom)
    with pytest.raises(RuntimeError, match="写默认授权时出错"):
        await scene.install(package)

    assert _nothing_written(scene)


async def test_a_cleanup_that_fails_is_only_logged(
    scene: PackageScene, caplog: pytest.LogCaptureFixture
) -> None:
    package = function_package()
    scene.publish(package)
    scene.ports.archives.save_failure = ArchiveUnavailableError("save_failed")
    scene.ports.archives.delete_failure = ArchiveUnavailableError("delete_failed")

    response = await scene.install(package)

    assert response.json()["code"] == "PACKAGE_ARCHIVE_NOT_SAVED"
    assert scene.memory.tools == {}
    # 留下的制品没有版本引用，日志里有它的键；存储恢复以后再装，写的是另一个对象
    (left,) = scene.ports.archives.objects
    assert f"toolhub.package.archive_cleanup_failed: {left}" in caplog.messages
    scene.ports.archives.save_failure = scene.ports.archives.delete_failure = None
    assert (await scene.install(package)).status_code == HTTPStatus.CREATED
    (version,) = scene.memory.package_versions.values()
    assert list(scene.ports.archives.objects) == [left, version.object_key]


@dataclass
class _Boto:
    """boto 客户端的替身。第一次 PUT 写进去了才报错；DELETE 发出去以后，等到 server 放开才处理。"""

    objects: dict[str, bytes] = field(default_factory=dict)
    server: threading.Event = field(default_factory=threading.Event)
    deleted: threading.Event = field(default_factory=threading.Event)

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        first = not self.objects
        self.objects[Key] = Body
        if first:
            raise ConnectionError("storage.test 没有回应")

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        self.server.wait(WAIT_SECONDS)
        self.objects.pop(Key, None)
        self.deleted.set()

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        return {"ContentLength": len(self.objects[Key])}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        return {"Body": io.BytesIO(self.objects[Key])}


async def test_a_late_delete_cannot_reach_the_next_install(
    scene: PackageScene, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """清理超时以后，发出去的 DELETE 收不回来（boto 在线程里跑）。这时再装同一个版本，迟到的删除
    不能把刚装好的制品删掉。"""
    package = function_package()
    scene.publish(package)
    boto, storage = _Boto(), S3StorageClient(test_settings)
    storage._client = boto
    archives = ObjectArchives(storage)
    ports = replace(scene.ports.ports(), archives=archives)
    scene.harness.app.state.toolhub_packages = ports
    monkeypatch.setattr(package_storage, "CLEANUP_SECONDS", 0.05)

    assert (await scene.install(package)).json()["code"] == "PACKAGE_ARCHIVE_NOT_SAVED"
    again = await scene.install(package)
    boto.server.set()
    assert await asyncio.to_thread(boto.deleted.wait, WAIT_SECONDS)

    assert again.status_code == HTTPStatus.CREATED, again.text
    (version,) = scene.memory.package_versions.values()
    assert list(boto.objects) == [version.object_key]
    assert await archives.read(version.object_key, version.sha256) == package.data


# ---------------------------------------------------------------- 幂等和指标


async def test_a_repeated_request_replays_the_first_result(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)
    headers = {"Idempotency-Key": "install-1"}

    first = await scene.install(package, headers=headers)
    again = await scene.install(package, headers=headers)

    assert (first.status_code, again.status_code) == (201, 201)
    assert again.json() == first.json()
    assert again.headers["ETag"] == first.headers["ETag"]
    assert len(scene.ports.store.fetched) == 1
    assert len(scene.successes(ACTION)) == 1
    other = await scene.install(package, headers=headers, name="另一个名字")
    assert (other.status_code, other.json()["code"]) == (409, "IDEMPOTENCY_KEY_CONFLICT")


async def test_a_failed_install_can_be_retried_with_the_same_key(scene: PackageScene) -> None:
    package = function_package()
    scene.publish(package)
    headers = {"Idempotency-Key": "install-1"}
    scene.ports.store.failure = StoreUnreachableError("超时")
    assert (await scene.install(package, headers=headers)).status_code == HTTPStatus.BAD_GATEWAY
    scene.ports.store.failure = None
    assert (await scene.install(package, headers=headers)).status_code == HTTPStatus.CREATED


async def test_installs_are_counted_by_result(scene: PackageScene, test_settings: Settings) -> None:
    telemetry = TelemetryManager(test_settings)
    scene.harness.app.state.telemetry = telemetry
    package = function_package()
    scene.publish(package)
    headers = {"Idempotency-Key": "install-1"}
    for _ in range(2):  # 第二次是回放，不算
        await scene.install(package, headers=headers)
    await scene.install(package)

    def count(result: str) -> float | None:
        name = "ap_toolhub_package_install_total"
        return telemetry.registry.get_sample_value(name, {"result": result})

    assert count("success") == 1
    assert count("PACKAGE_ALREADY_INSTALLED") == 1
