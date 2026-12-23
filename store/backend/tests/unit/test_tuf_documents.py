"""目录和吊销清单的内容、排列（docs/design/store-v1.md 5.3）。结构见 docs/api/agentpkg/。"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from app.enums import VersionStatus
from app.packages.rules import inspect_package
from app.tuf.documents import render_catalog, render_revocations
from app.tuf.layout import package_paths
from app.tuf.releases import Release
from tests.support.packages import (
    FUNCTION_ID,
    SKILL_ID,
    function_manifest,
    function_package,
    skill_manifest,
    skill_package,
)

pytestmark = pytest.mark.unit

SCHEMAS = Path(__file__).resolve().parents[4] / "docs" / "api" / "agentpkg"
NOON = datetime(2027, 1, 4, 12, 0, tzinfo=UTC)


def _release(
    version: str = "1.0.0",
    target: VersionStatus = VersionStatus.PUBLISHED,
    *,
    package_id: str = FUNCTION_ID,
    **manifest: Any,
) -> Release:
    if package_id == SKILL_ID:
        data = skill_package(skill_manifest(version=version, **manifest))
    else:
        data = function_package(function_manifest(id=package_id, version=version, **manifest))
    inspected = inspect_package(data)
    return Release(
        version_id=f"ver_{version}",
        package_id=package_id,
        package_type=inspected.identity.type,
        publisher_name="example",
        publisher_display_name="示例科技",
        version=version,
        status=VersionStatus.SIGNING,
        target=target,
        sha256=inspected.sha256,
        size=inspected.size,
        object_key="uploads/test.agentpkg",
        manifest=inspected.facts.manifest,
        risk=inspected.facts.risk,
        permissions=inspected.facts.permissions,
        permissions_sha256=inspected.facts.permissions_sha256,
        published_at=NOON,
        revoked_at=NOON,
        revoked_reason="malicious",
        revoked_note="",
    )


def _catalog(
    releases: Iterable[Release],
    paths: Iterable[str] = (),
    *,
    now: datetime = NOON,
    previous: bytes | None = None,
) -> Any:
    raw = render_catalog(releases, set(paths), now=now, previous=previous)
    document = json.loads(raw)
    _validate(document, "catalog-v1")
    return document


def _validate(document: Any, schema: str) -> None:
    text = (SCHEMAS / f"{schema}.schema.json").read_text(encoding="utf-8")
    Draft202012Validator(json.loads(text)).validate(document)


def test_versions_are_listed_from_high_to_low() -> None:
    """按 SemVer 比，不按字母：10 大于 9，预发布版排在同号正式版的后面。"""
    shuffled = ["1.9.0", "2.0.0", "1.10.0", "2.0.0-rc.2", "2.0.0-rc.10", "1.9.1"]
    (package,) = _catalog(_release(version) for version in shuffled)["packages"]
    assert [item["version"] for item in package["versions"]] == [
        "2.0.0",
        "2.0.0-rc.10",
        "2.0.0-rc.2",
        "1.10.0",
        "1.9.1",
        "1.9.0",
    ]


def test_packages_are_listed_by_id() -> None:
    ids = ["com.example/zebra", SKILL_ID, "com.example.tools/apple", FUNCTION_ID]
    packages = _catalog(_release(package_id=package_id) for package_id in ids)["packages"]
    assert [package["id"] for package in packages] == sorted(ids)


@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        ({"1.0.0": "published", "2.0.0-rc.1": "published"}, "1.0.0"),
        ({"1.0.0": "published", "1.1.0": "withdrawn"}, "1.0.0"),
        ({"1.0.0-rc.1": "published", "0.9.0": "withdrawn"}, "1.0.0-rc.1"),
        ({"1.0.0": "withdrawn", "1.1.0": "withdrawn"}, "1.1.0"),
    ],
    ids=["正式版优先", "已发布的优先", "只有预发布版在架", "全撤回了"],
)
def test_which_version_names_the_package(versions: dict[str, str], expected: str) -> None:
    releases = [
        _release(version, VersionStatus(status), displayName=f"名称 {version}")
        for version, status in versions.items()
    ]
    (package,) = _catalog(releases)["packages"]
    assert package["displayName"] == f"名称 {expected}"


def test_optional_fields() -> None:
    """没有 README、图标时是 null；没写依赖时是空列表。"""
    release = _release()
    (entry,) = _catalog([release])["packages"][0]["versions"]
    assert (entry["readme"], entry["icon"], entry["runtime"]) == (None, None, [])
    paths = package_paths(FUNCTION_ID, "1.0.0")
    with_files = _release(runtime={"base": "python-3.13", "requires": ["httpx>=0.27"]})
    (entry,) = _catalog([with_files], [paths.readme, paths.icon])["packages"][0]["versions"]
    assert (entry["readme"], entry["icon"]) == (paths.readme, paths.icon)
    assert entry["runtime"] == ["httpx>=0.27"]


def test_generated_at_changes_only_with_the_content() -> None:
    later = NOON + timedelta(hours=1)
    first = render_catalog([_release()], set(), now=NOON, previous=None)
    assert render_catalog([_release()], set(), now=later, previous=first) == first
    changed = render_catalog([_release("1.1.0")], set(), now=later, previous=first)
    assert json.loads(changed)["generatedAt"] == "2027-01-04T13:00:00Z"
    assert json.loads(first)["generatedAt"] == "2027-01-04T12:00:00Z"


def test_times_are_written_in_utc() -> None:
    """数据库连接的时区不是 UTC 时，写出来的也要是 UTC。"""
    shanghai = NOON.astimezone(timezone(timedelta(hours=8)))
    assert _catalog([], now=shanghai)["generatedAt"] == "2027-01-04T12:00:00Z"


def test_revocations_only_grow() -> None:
    """上一份里有、这次没给的照样留着；给了的按数据库里的写。"""
    oldest = _release("1.0.0", VersionStatus.REVOKED)
    first = render_revocations([_release("1.9.0", VersionStatus.REVOKED), oldest], previous=None)
    second = render_revocations([_release("1.10.0", VersionStatus.REVOKED)], previous=first)
    document = json.loads(second)
    _validate(document, "revocations-v1")
    assert [item["version"] for item in document["revocations"]] == ["1.0.0", "1.9.0", "1.10.0"]
    assert document["revocations"][0] == {
        "package": FUNCTION_ID,
        "version": "1.0.0",
        "sha256": oldest.sha256,
        "reason": "malicious",
        "note": "",
        "revokedAt": "2027-01-04T12:00:00Z",
    }


def test_same_revocations_give_the_same_bytes() -> None:
    releases = [_release(version, VersionStatus.REVOKED) for version in ("1.0.0", "1.1.0")]
    first = render_revocations(releases, previous=None)
    assert render_revocations(reversed(releases), previous=None) == first
    assert render_revocations(releases, previous=first) == first
    assert render_revocations([], previous=first) == first
