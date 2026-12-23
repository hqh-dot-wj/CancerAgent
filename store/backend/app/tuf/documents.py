"""目录和吊销清单（docs/design/store-v1.md 5.3，结构见 docs/api/agentpkg/ 的两个 schema）。

同样的状态得到同样的字节：键排序、不留空白，包按 ID 排，版本从高到低排。目录的 generatedAt 是例外：
内容没变时沿用旧的那一份，变了才写这次的时间。
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Container, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from app.enums import VersionStatus
from app.packages.versions import VersionKey, version_key
from app.tuf.layout import package_paths
from app.tuf.releases import Release

SCHEMA_VERSION = 1


def _time(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _encode(document: Mapping[str, Any]) -> bytes:
    text = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return text.encode()


def _headline_rank(release: Release) -> tuple[bool, bool, VersionKey]:
    """名称和简介用哪个版本的：先看已发布的，再看正式版，再看版本号。"""
    is_published = release.target is VersionStatus.PUBLISHED
    return is_published, "-" not in release.version, version_key(release.version)


def _version_entry(release: Release, paths: Container[str]) -> dict[str, Any]:
    files = package_paths(release.package_id, release.version)
    return {
        "version": release.version,
        "status": release.target.value,
        "publishedAt": _time(release.published_at),
        "platform": release.manifest["platform"],
        "runtime": release.manifest["runtime"].get("requires", []),
        "risk": release.risk,
        "permissions": release.permissions,
        "permissionsSha256": release.permissions_sha256,
        "artifact": files.artifact,
        "readme": files.readme if files.readme in paths else None,
        "icon": files.icon if files.icon in paths else None,
    }


def _package_entry(releases: Sequence[Release], paths: Container[str]) -> dict[str, Any]:
    """名称和简介取自审核过的清单，不取 package 表：那里是最近一次上传的，可能还没审。"""
    headline = max(releases, key=_headline_rank)
    ordered = sorted(releases, key=lambda item: version_key(item.version), reverse=True)
    return {
        "id": headline.package_id,
        "type": headline.package_type,
        "displayName": headline.manifest["displayName"],
        "summary": headline.manifest["summary"],
        "publisher": {
            "name": headline.publisher_name,
            "displayName": headline.publisher_display_name,
        },
        "versions": [_version_entry(item, paths) for item in ordered],
    }


def render_catalog(
    releases: Iterable[Release], paths: Container[str], *, now: datetime, previous: bytes | None
) -> bytes:
    """releases 是已发布和已撤回的版本，paths 是这一版 targets 里的全部路径。"""
    grouped: dict[str, list[Release]] = defaultdict(list)
    for release in releases:
        grouped[release.package_id].append(release)
    packages = [_package_entry(grouped[package_id], paths) for package_id in sorted(grouped)]
    if previous is not None and json.loads(previous)["packages"] == packages:
        return previous
    return _encode(
        {"schemaVersion": SCHEMA_VERSION, "generatedAt": _time(now), "packages": packages}
    )


def render_revocations(releases: Iterable[Release], *, previous: bytes | None) -> bytes:
    """releases 是被吊销的版本。只增不减：上一份里有、数据库里没有的也留着。"""
    listed = json.loads(previous)["revocations"] if previous is not None else []
    entries = {(item["package"], item["version"]): item for item in listed}
    for release in releases:
        entries[release.package_id, release.version] = {
            "package": release.package_id,
            "version": release.version,
            "sha256": release.sha256,
            "reason": release.revoked_reason,
            "note": release.revoked_note,
            "revokedAt": _time(release.revoked_at),
        }
    ordered = sorted(entries.values(), key=lambda item: (item["package"], _entry_rank(item)))
    return _encode({"schemaVersion": SCHEMA_VERSION, "revocations": ordered})


def _entry_rank(entry: Mapping[str, Any]) -> VersionKey:
    return version_key(entry["version"])
