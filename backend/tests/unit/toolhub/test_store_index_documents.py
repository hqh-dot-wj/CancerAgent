"""目录和吊销清单的校验，以及转成目录表的行（docs/design/store-v1.md 5.3、6.2 第 5 步）。

有一处看不懂或者对不上，就整份不要：宁可停在上一份目录，也不照着一半的内容改库。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.toolhub.enums import StoreSyncError
from app.toolhub.store_client import documents
from app.toolhub.store_client.catalog import IndexRows, build_rows
from app.toolhub.store_client.documents import read_catalog, read_revocations
from app.toolhub.store_client.failures import IndexInvalidError
from tests.helpers.agentpkg import SamplePackage, function_package, png_icon, skill_package
from tests.helpers.tuf_repo import TufRepo

pytestmark = pytest.mark.unit

CONTRACT_DIR = Path(__file__).parents[4] / "docs" / "api" / "agentpkg"
SCHEMA_DIR = Path(documents.__file__).parent / "schemas"
WITH_FILES = {"README.md": "# 文本工具\n", "icon.png": png_icon()}


def _repo(*packages: SamplePackage) -> TufRepo:
    repo = TufRepo()
    repo.publish(*(packages or (function_package("1.0.0", files=WITH_FILES),)))
    return repo


def _rows(repo: TufRepo, catalog: dict[str, Any] | None = None) -> IndexRows:
    listed = {"schemaVersion": 1, "revocations": repo.revocations}
    return build_rows(catalog or repo.catalog(), listed, repo.targets)


def _raw(document: object) -> bytes:
    return json.dumps(document).encode()


# ---------------------------------------------------------------- schema


@pytest.mark.parametrize("name", [documents.CATALOG_SCHEMA, documents.REVOCATIONS_SCHEMA])
def test_schema_copy_matches_the_contract(name: str) -> None:
    """平台带的 schema 和契约目录里的逐字节相同，不会各改各的。"""
    assert (SCHEMA_DIR / name).read_bytes() == (CONTRACT_DIR / name).read_bytes()


def test_new_fields_from_a_newer_store_are_ignored() -> None:
    """仓库以后加的字段不影响旧平台同步。"""
    repo = _repo()
    catalog = repo.catalog()
    catalog["region"] = "cn"
    catalog["packages"][0]["tags"] = ["文本"]
    catalog["packages"][0]["versions"][0]["downloads"] = 3
    assert _rows(repo, read_catalog(_raw(catalog))) == _rows(repo)

    revocations = {"schemaVersion": 1, "revocations": [], "next": None}
    assert read_revocations(_raw(revocations)) == revocations


def _set(path: str, value: object) -> Callable[[dict[str, Any]], None]:
    """改目录里第一个包的第一个版本；path 用点分开。"""

    def change(catalog: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        item: Any = catalog["packages"][0]["versions"][0]
        for name in parents:
            item = item[name]
        item[last] = value

    return change


@pytest.mark.parametrize(
    ("change", "where"),
    [
        (lambda catalog: catalog.update(schemaVersion=2), "$.schemaVersion"),
        (lambda catalog: catalog.pop("generatedAt"), "$"),
        (lambda catalog: catalog["packages"][0].update(type="theme"), "$.packages[0].type"),
        (_set("status", "yanked"), "$.packages[0].versions[0].status"),
        (_set("risk", "L9"), "$.packages[0].versions[0].risk"),
        (_set("artifact", "other/file.agentpkg"), "$.packages[0].versions[0].artifact"),
        (_set("permissions.filesystem", ["/"]), "$.packages[0].versions[0].permissions"),
    ],
    ids=["version", "missing", "type", "status", "risk", "artifact", "unknown-permission"],
)
def test_catalog_the_platform_cannot_read_is_refused(
    change: Callable[[dict[str, Any]], object], where: str
) -> None:
    """不认识的取值、缺字段，以及权限摘要里多出来的键，都不接受；说明里只有位置，没有内容。"""
    catalog = _repo().catalog()
    change(catalog)
    with pytest.raises(IndexInvalidError) as caught:
        read_catalog(_raw(catalog))
    assert caught.value.code == StoreSyncError.STORE_METADATA_INVALID
    assert str(caught.value) == f"仓库目录不合规，位置 {where}"


@pytest.mark.parametrize(
    "raw", [b"", b"{", b"\xff\xfe", b"[" * 200_000], ids=["empty", "cut", "binary", "nested"]
)
def test_not_json_is_refused(raw: bytes) -> None:
    with pytest.raises(IndexInvalidError, match="吊销清单不是合法的 JSON"):
        read_revocations(raw)


def test_unknown_revoke_reason_is_refused() -> None:
    repo = _repo()
    package = function_package("1.0.0", files=WITH_FILES)
    repo.revoke(package, reason="spite")
    with pytest.raises(IndexInvalidError, match=r"吊销清单不合规，位置 \$\.revocations\[0\]"):
        read_revocations(_raw({"schemaVersion": 1, "revocations": repo.revocations}))


# ---------------------------------------------------------------- 转成行


def test_rows_take_length_and_hash_from_signed_targets() -> None:
    """制品的长度和 sha256 只认签名的 targets；README、图标没有时是空。"""
    package = function_package("1.0.0", files=WITH_FILES)
    bare = skill_package("0.1.0")
    rows = _rows(_repo(package, bare))

    by_id = {row["package_id"]: row for row in rows.versions}
    listed = by_id[package.id]
    assert (listed["sha256"], listed["length"]) == (package.sha256, package.size)
    assert listed["target_path"] == package.target_path
    assert listed["readme_path"] == package.sibling_target("README.md")
    assert listed["icon_path"] == package.sibling_target("icon.png")
    assert (listed["permissions"], listed["risk"]) == (package.permissions, "L0")
    assert (by_id[bare.id]["readme_path"], by_id[bare.id]["icon_path"]) == (None, None)
    assert {row["id"]: row["type"] for row in rows.packages} == {
        package.id: "function",
        bare.id: "skill",
    }


def test_latest_version_is_the_highest_published_release() -> None:
    """按 SemVer 比，不看先后；预发布的、撤回的不算。"""
    repo = _repo(function_package("1.10.0"), function_package("1.9.0"))
    repo.publish(function_package("2.0.0-rc.1"), function_package("3.0.0"))
    repo.withdraw(function_package("3.0.0"))
    [package] = _rows(repo).packages
    assert package["latest_version"] == "1.10.0"


def test_package_with_only_prereleases_has_no_latest_version() -> None:
    [package] = _rows(_repo(function_package("1.0.0-beta.1"))).packages
    assert package["latest_version"] is None


def test_updated_at_is_the_newest_publish_time() -> None:
    repo = _repo()
    repo.publish(function_package("1.0.1"), publishedAt="2026-11-05T06:07:08Z")
    [package] = _rows(repo).packages
    assert package["updated_at"].isoformat() == "2026-11-05T06:07:08+00:00"


def test_revoked_versions_come_only_from_the_revocation_list() -> None:
    """吊销的版本不在目录里也有一行；一个版本都不剩的包不再出现。"""
    old, new = function_package("1.0.0"), function_package("1.1.0")
    repo = _repo(old, new)
    repo.revoke(old, reason="vulnerability", note="依赖里有漏洞")
    rows = _rows(repo)
    [revoked] = [row for row in rows.versions if row["status"] == "revoked"]
    assert (revoked["version"], revoked["revoked_reason"]) == ("1.0.0", "vulnerability")
    assert (revoked["revoked_note"], revoked["sha256"]) == ("依赖里有漏洞", old.sha256)
    assert [row["id"] for row in rows.packages] == [new.id]

    repo.revoke(new)
    rows = _rows(repo)
    assert rows.packages == []
    assert {row["version"] for row in rows.versions} == {"1.0.0", "1.1.0"}


def test_revocation_wins_over_a_catalog_that_still_lists_the_version() -> None:
    package = function_package("1.0.0")
    repo = _repo(package)
    catalog = repo.catalog()
    repo.revoke(package)
    rows = _rows(repo, catalog)
    assert (rows.packages, [row["status"] for row in rows.versions]) == ([], ["revoked"])


def test_repeated_revocations_make_one_row() -> None:
    package = function_package("1.0.0")
    repo = _repo(package)
    repo.revoke(package)
    repo.revoke(package, reason="other")
    assert len(_rows(repo).versions) == 1


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (_set("version", "1.0"), "版本号不是 SemVer"),
        (_set("version", "1.0.0+build.5"), "版本号不是 SemVer"),
        (_set("risk", "L1"), "类型、风险等级不一致"),
        (_set("permissions.network", ["api.example.com"]), "权限摘要和摘要值对不上"),
        (_set("permissions.secrets", ["\ud800"]), "权限摘要和摘要值对不上"),
        (_set("artifact", "packages/com.example/text-tools/1.0.0/x"), "签名索引里没有的文件"),
        (_set("icon", "packages/com.example/text-tools/1.0.0/y.png"), "签名索引里没有的文件"),
        (_set("publishedAt", "2026-02-30T00:00:00Z"), "不存在的时间"),
        (
            lambda catalog: catalog["packages"].append(catalog["packages"][0]),
            "com.example/text-tools 出现了不止一次",
        ),
        (
            lambda catalog: catalog["packages"][0].update(
                versions=catalog["packages"][0]["versions"] * 2
            ),
            "com.example/text-tools 1.0.0 出现了不止一次",
        ),
        (lambda catalog: catalog["packages"][0].update(id="../etc"), "不是合规的包 ID"),
        (lambda catalog: catalog["packages"][0].update(id="text-tools"), "不是合规的包 ID"),
    ],
    ids=[
        "short-version",
        "build-metadata",
        "risk",
        "permissions",
        "surrogate",
        "artifact",
        "icon",
        "time",
        "same-package-twice",
        "same-version-twice",
        "path-like-id",
        "no-namespace",
    ],
)
def test_content_that_does_not_add_up_is_refused(
    change: Callable[[dict[str, Any]], object], problem: str
) -> None:
    """schema 查不出的：摘要对不上时，页面上显示的权限就不是管理员确认的那一份。"""
    repo = _repo()
    catalog = repo.catalog()
    change(catalog)
    with pytest.raises(IndexInvalidError, match=problem):
        _rows(repo, read_catalog(_raw(catalog)))
