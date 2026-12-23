"""直接往库里放包和版本，不走上传、检查和发布；需要看文件的把制品一起放进内存里的对象存储。"""

from __future__ import annotations

import hashlib
import itertools
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import PackageType, RevokeReason, VersionStatus
from app.ids import utcnow
from app.packages.tables import PackageTable, PackageVersionTable
from app.publishers.tables import PublisherTable
from app.storage import Bucket, upload_key
from tests.support.packages import FUNCTION_ID, function_manifest
from tests.support.storage import MemoryStorage

UPLOADER = "acc_test"
_ARTIFACT = b"test-artifact"
_NOT_INSPECTED = (VersionStatus.CHECKING, VersionStatus.REJECTED)
# 真的 ID 按毫秒递增，同一毫秒里的先后不定；测试里连着建的几个版本要分得出先后，所以自己编号
_sequence = itertools.count(1)


def permission_summary(**overrides: Any) -> dict[str, Any]:
    """L0 的函数包的权限摘要（docs/design/store-v1.md 3.6）。"""
    summary: dict[str, Any] = {
        "type": "function",
        "risk": "L0",
        "network": [],
        "subprocess": False,
        "limits": {"timeoutSeconds": 30, "memoryMb": 256},
        "actions": [{"name": "echo", "sideEffect": False}],
        "secrets": [],
        "runtime": [],
    }
    return summary | overrides


async def add_package(
    session: AsyncSession,
    publisher: PublisherTable,
    package_id: str = FUNCTION_ID,
    *,
    package_type: PackageType = PackageType.FUNCTION,
    display_name: str = "回声",
) -> PackageTable:
    package = PackageTable(
        id=package_id,
        publisher_id=publisher.id,
        type=package_type.value,
        display_name=display_name,
        summary="把输入的文字原样返回",
    )
    session.add(package)
    await session.flush()
    return package


def _inspected_columns(version: str, permissions: dict[str, Any] | None) -> dict[str, Any]:
    summary = permissions or permission_summary()
    return {
        "manifest": function_manifest(version=version),
        "risk": summary["risk"],
        "permissions": summary,
        "permissions_sha256": "0" * 64,
    }


async def add_version(
    session: AsyncSession,
    package: PackageTable,
    version: str = "1.0.0",
    status: VersionStatus = VersionStatus.PUBLISHED,
    *,
    inspected: bool | None = None,
    permissions: dict[str, Any] | None = None,
    artifact: tuple[MemoryStorage, bytes] | None = None,
    **columns: Any,
) -> PackageVersionTable:
    """inspected 不给时按状态定；columns 直接写到同名的列上。后建的 ID 总是大一些。"""
    version_id = f"ver_{next(_sequence):032x}"
    key = upload_key(version_id)
    data = artifact[1] if artifact is not None else _ARTIFACT
    values: dict[str, Any] = {
        "id": version_id,
        "package_id": package.id,
        "version": version,
        "status": status.value,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "object_key": key,
        "uploaded_by": UPLOADER,
    }
    if inspected or (inspected is None and status not in _NOT_INSPECTED):
        values |= _inspected_columns(version, permissions)
    if status in (VersionStatus.PUBLISHED, VersionStatus.WITHDRAWN):
        values["published_at"] = utcnow()
    if status is VersionStatus.REVOKED:
        values |= {"revoked_reason": RevokeReason.OTHER.value, "revoked_by": "acc_test"}
    row = PackageVersionTable(**(values | columns))
    session.add(row)
    await session.flush()
    if artifact is not None:
        await artifact[0].put(Bucket.PRIVATE, key, data)
    return row
