"""仓库目录和同步状态的查询（docs/design/store-v1.md 6.3）。

目录里的包可能随时整体替换：调用方拿到 None 时按「仓库里没有」处理。
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.toolhub.enums import StoreVersionStatus
from app.toolhub.store_tables import (
    SYNC_STATE_ID,
    StorePackageTable,
    StorePackageVersionTable,
    StoreSyncStateTable,
)

__all__ = [
    "get_store_package",
    "get_store_version",
    "get_sync_state",
    "latest_store_versions",
    "list_store_versions",
]

_P = StorePackageTable
_V = StorePackageVersionTable


async def get_sync_state(session: AsyncSession) -> StoreSyncStateTable | None:
    """还没同步过时为空。"""
    return await session.get(StoreSyncStateTable, SYNC_STATE_ID)


async def get_store_package(session: AsyncSession, package_id: str) -> StorePackageTable | None:
    return await session.get(_P, package_id)


async def get_store_version(
    session: AsyncSession, package_id: str, version: str
) -> StorePackageVersionTable | None:
    """含已撤回、已吊销的，状态由调用方判断。"""
    return await session.get(_V, (package_id, version))


async def list_store_versions(
    session: AsyncSession, package_id: str, *, include_revoked: bool = False
) -> list[StorePackageVersionTable]:
    """一个包的版本，不排序（调用方按 SemVer 排）；默认不含吊销的。"""
    stmt = select(_V).where(_V.package_id == package_id)
    if not include_revoked:
        stmt = stmt.where(_V.status != StoreVersionStatus.REVOKED.value)
    return list((await session.execute(stmt)).scalars().all())


async def latest_store_versions(
    session: AsyncSession, package_ids: Collection[str]
) -> dict[str, str]:
    """包 ID → 最新的正式版；目录里没有的、只有预发布版的不出现。"""
    ids = sorted(set(package_ids))
    if not ids:
        return {}
    stmt = select(_P.id, _P.latest_version).where(_P.id.in_(ids), _P.latest_version.is_not(None))
    rows = (await session.execute(stmt)).all()
    return {package_id: str(version) for package_id, version in rows}
