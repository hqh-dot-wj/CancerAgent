"""目录和吊销清单转成两张目录表的行，写成和它们一样（docs/design/store-v1.md 6.2、6.3）。

- schema 管不到的也在这里查，有一处不对就整次失败：版本号的写法、权限摘要和摘要值是否一致、引用的
  文件在不在签名的 targets 里；
- 制品的长度和 sha256 取 targets 里的，不取目录里的；
- 吊销清单里的版本在目录里多半已经没有，只写清单给的几列；目录里还有的，以吊销为准；
- 只写有变化的行。安装、升级时会锁住目录里的那一行（repo/packages.py）：全删了重写的话，等在锁上的
  请求会以为仓库里没有这个版本。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from importlib.resources import files
from typing import Any, cast

from sqlalchemy import Table, bindparam, delete, insert, select, update
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from tuf.api.metadata import TargetFile

from app.core.database import Base
from app.toolhub.enums import StoreVersionStatus
from app.toolhub.packages import rules
from app.toolhub.packages.versions import is_prerelease, newest_first
from app.toolhub.store_client.failures import IndexInvalidError
from app.toolhub.store_tables import StorePackageTable, StorePackageVersionTable

__all__ = ["IndexRows", "build_rows", "replace_catalog"]

type Row = dict[str, Any]  # 列名到值，每一列都有

HASH_ALGORITHM = "sha256"
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# 批量写入要求每一行的列相同，没有的写空
_EMPTY_VERSION: Row = dict.fromkeys(
    column.key for column in StorePackageVersionTable.__table__.columns
)


@dataclass(frozen=True, slots=True)
class IndexRows:
    """两张表应有的全部行。"""

    packages: list[Row]
    versions: list[Row]


@lru_cache(maxsize=2)
def _manifest_pattern(name: str) -> re.Pattern[str]:
    """包 ID、版本号和清单用同一条规则：地址、对象存储的键按包 ID 拼，版本号要能排序。"""
    text = files(rules).joinpath("manifest-v1.schema.json").read_text(encoding="utf-8")
    return re.compile(json.loads(text)["$defs"][name]["pattern"])


def _require(ok: bool, problem: str) -> None:
    if not ok:
        raise IndexInvalidError(f"仓库目录不合规：{problem}")


def _require_unique(rows: Sequence[Row], *key: str) -> None:
    counts = Counter(tuple(row[name] for name in key) for row in rows)
    repeated = next((item for item, count in counts.items() if count > 1), ())
    _require(not repeated, f"{' '.join(repeated)} 出现了不止一次")


def _time(value: str) -> datetime:
    try:
        return datetime.strptime(value, _TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError as exc:
        raise IndexInvalidError(f"仓库目录或吊销清单里有不存在的时间：{value}") from exc


def _check_permissions(package_type: str, item: Mapping[str, Any], label: str) -> None:
    """页面显示的是摘要的内容，安装时确认的是摘要值：两样对不上，管理员看到的就不是他确认的。"""
    summary = item["permissions"]
    same = (summary["type"], summary["risk"]) == (package_type, item["risk"])
    _require(same, f"{label} 的权限摘要和外层的类型、风险等级不一致")
    try:
        matched = rules.permissions_digest(summary) == item["permissionsSha256"]
    except UnicodeEncodeError:  # 落单的代理项：JSON 里写得出来，编不成 UTF-8
        matched = False
    _require(matched, f"{label} 的权限摘要和摘要值对不上")


def _version_row(
    package: Mapping[str, Any], item: Mapping[str, Any], targets: Mapping[str, TargetFile]
) -> Row:
    label = f"{package['id']} {item['version']}"
    semver = _manifest_pattern("version").fullmatch(item["version"])
    _require(semver is not None, f"{label} 的版本号不是 SemVer")
    _check_permissions(package["type"], item, label)
    paths = (item["artifact"], item["readme"], item["icon"])
    signed = all(path in targets for path in paths if path is not None)
    _require(signed, f"{label} 引用了签名索引里没有的文件")
    artifact = targets[item["artifact"]]
    _require(HASH_ALGORITHM in artifact.hashes, f"{label} 的制品在签名索引里没有 sha256")
    return _EMPTY_VERSION | {
        "package_id": package["id"],
        "version": item["version"],
        "status": item["status"],
        "risk": item["risk"],
        "permissions": item["permissions"],
        "permissions_sha256": item["permissionsSha256"],
        "platform": item["platform"],
        "runtime": item["runtime"],
        "target_path": item["artifact"],
        "length": artifact.length,
        "sha256": artifact.hashes[HASH_ALGORITHM],
        "readme_path": item["readme"],
        "icon_path": item["icon"],
        "published_at": _time(item["publishedAt"]),
    }


def _revoked_row(item: Mapping[str, Any]) -> Row:
    return _EMPTY_VERSION | {
        "package_id": item["package"],
        "version": item["version"],
        "status": StoreVersionStatus.REVOKED.value,
        "revoked_reason": item["reason"],
        "revoked_note": item["note"],
        "revoked_at": _time(item["revokedAt"]),
        "runtime": [],
        "sha256": item["sha256"],
    }


def _package_row(package: Mapping[str, Any], versions: Sequence[Row]) -> Row:
    releases = newest_first(
        row["version"]
        for row in versions
        if row["status"] == StoreVersionStatus.PUBLISHED and not is_prerelease(row["version"])
    )
    return {
        "id": package["id"],
        "type": package["type"],
        "display_name": package["displayName"],
        "summary": package["summary"],
        "publisher_name": package["publisher"]["name"],
        "publisher_display_name": package["publisher"]["displayName"],
        "latest_version": releases[0] if releases else None,
        "updated_at": max(row["published_at"] for row in versions),
    }


def build_rows(
    catalog: Mapping[str, Any], revocations: Mapping[str, Any], targets: Mapping[str, TargetFile]
) -> IndexRows:
    """catalog、revocations 已经过了 schema；targets 是同一份签名索引里的全部目标文件。"""
    revoked = {(item["package"], item["version"]): item for item in revocations["revocations"]}
    rows = IndexRows([], [_revoked_row(item) for item in revoked.values()])
    for package in catalog["packages"]:
        package_id = package["id"]
        named = _manifest_pattern("packageId").fullmatch(package_id)
        _require(named is not None, f"{package_id} 不是合规的包 ID")
        listed = [
            _version_row(package, item, targets)
            for item in package["versions"]
            if (package_id, item["version"]) not in revoked
        ]
        if listed:
            rows.packages.append(_package_row(package, listed))
            rows.versions.extend(listed)
    _require_unique(rows.packages, "id")
    _require_unique(rows.versions, "package_id", "version")
    return rows


async def _write(session: AsyncSession, model: type[Base], rows: Sequence[Row]) -> None:
    """让表里正好是 rows：多出来的删掉，新的插入，不一样的更新。"""
    table = cast(Table, model.__table__)
    key = table.primary_key.columns.keys()
    current = (await session.execute(select(table))).mappings().all()
    stored = {tuple(row[name] for name in key): dict(row) for row in current}
    wanted = {tuple(row[name] for name in key): row for row in rows}
    gone = [dict(zip(key, item, strict=True)) for item in stored.keys() - wanted.keys()]
    added = [row for item, row in wanted.items() if item not in stored]
    changed = [row for item, row in wanted.items() if item in stored and stored[item] != row]
    if gone:
        same = [table.columns[name] == bindparam(name) for name in key]
        await session.execute(delete(table).where(*same), gone)
    if added:
        await session.execute(insert(model), added)
    if changed:
        await session.execute(update(model), changed)


async def replace_catalog(session: AsyncSession, rows: IndexRows) -> None:
    """提交之前，别的事务看到的是旧的一份，不会看到一半。"""
    try:
        await _write(session, StorePackageTable, rows.packages)
        await _write(session, StorePackageVersionTable, rows.versions)
    except (DataError, IntegrityError, UnicodeEncodeError) as exc:
        # NUL、落单的代理项这类 schema 查不出、数据库不收的内容
        raise IndexInvalidError("仓库目录里有存不进库的内容") from exc
