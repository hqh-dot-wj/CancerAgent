"""从仓库装的工具和它保留的版本的读写（docs/design/store-v1.md 7.1–7.5）。

加锁的顺序固定，几个写操作碰到一起也不会死锁：
1. lock_package：写一个包的制品、加它的版本行之前先取。写失败、版本清理、卸载以后删制品的，也要
   先取到这把锁，再确认没有版本引用它。卸载先删行、提交，再来取这把锁；
2. lock_store_version：目录里要装的那一行。同步改它（撤回、吊销）要等这个事务结束，之后就能看到
   刚装上的工具；
3. lock_tool：工具行。新建、修改绑定也从这一行开始锁（repo/bindings.py），和换版本总有先后；
4. lock_tool_bindings：per_binding 的工具，换版本时各绑定上的配置也要改。

PackageStore 是服务层用的端口：SQL 实现在这里，单测用 tests/helpers/toolhub_package_memory.py 的
内存实现，两者的行为由 tests/helpers/toolhub_package_contract.py 钉住。
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Protocol

from sqlalchemy import Select, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.toolhub.enums import InstallBlock, PackageVersionStatus
from app.toolhub.errors import tool_name_duplicate
from app.toolhub.package_errors import install_blocked
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.repo.bindings import translate_unique_violation
from app.toolhub.repo.tools import is_name_taken, lock_operations, lock_tool
from app.toolhub.store_tables import (
    SYNC_STATE_ID,
    StorePackageTable,
    StorePackageVersionTable,
    StoreSyncStateTable,
)
from app.toolhub.tables import InstalledToolTable, ToolBindingTable, ToolOperationTable

__all__ = [
    "PackageStore",
    "SqlPackageStore",
    "get_current_version",
    "installed_packages",
    "is_revoked",
    "list_package_versions",
]

TOOL_NAME_CONSTRAINT = "uq_installed_tool_name"
PACKAGE_ID_CONSTRAINT = "uq_installed_tool_package_id"
_LOCK_PREFIX = "toolhub.package"

_T = InstalledToolTable
_V = ToolPackageVersionTable
_B = ToolBindingTable
_SV = StorePackageVersionTable


async def installed_packages(
    session: AsyncSession, package_ids: Collection[str]
) -> dict[str, InstalledToolTable]:
    """包 ID → 装着它的工具；没装的不出现。"""
    ids = sorted(set(package_ids))
    if not ids:
        return {}
    rows = (await session.execute(select(_T).where(_T.package_id.in_(ids)))).scalars().all()
    return {str(row.package_id): row for row in rows}


def _versions_of(tool_id: str) -> Select[ToolPackageVersionTable]:
    return select(_V).where(_V.tool_id == tool_id).order_by(_V.installed_at.desc(), _V.id.desc())


async def list_package_versions(
    session: AsyncSession, tool_id: str
) -> list[ToolPackageVersionTable]:
    """保留着的全部版本，后装的在前。"""
    return list((await session.execute(_versions_of(tool_id))).scalars().all())


async def get_current_version(
    session: AsyncSession, tool: InstalledToolTable
) -> ToolPackageVersionTable | None:
    """当前版本的那一行；被吊销后状态是 revoked，所以按版本号找，不按状态。"""
    stmt = select(_V).where(_V.tool_id == tool.id, _V.version == tool.package_version)
    return (await session.execute(stmt)).scalar_one_or_none()


def is_revoked(row: ToolPackageVersionTable) -> bool:
    return row.status == PackageVersionStatus.REVOKED.value


# ---------------------------------------------------------------- 服务层用的端口


class PackageStore(Protocol):
    """读到的总是库里最新的：下载制品时事务已经放开，前后两次检查之间目录和工具都可能变了。"""

    async def lock_package(self, package_id: str) -> None:
        """事务级咨询锁，提交或回滚时释放。"""
        ...

    async def get_sync_state(self) -> StoreSyncStateTable | None:
        """还没同步过时为空。"""
        ...

    async def get_store_package(self, package_id: str) -> StorePackageTable | None: ...

    async def get_store_version(
        self, package_id: str, version: str
    ) -> StorePackageVersionTable | None:
        """含已撤回、已吊销的，状态由调用方判断。"""
        ...

    async def lock_store_version(
        self, package_id: str, version: str
    ) -> StorePackageVersionTable | None:
        """SELECT … FOR SHARE；目录里没有这一行时为空。"""
        ...

    async def list_store_versions(self, package_id: str) -> list[StorePackageVersionTable]:
        """目录里这个包的全部版本，不排序，含已撤回、已吊销的。"""
        ...

    async def get_installed(self, package_id: str) -> InstalledToolTable | None:
        """装着这个包的工具；没装过时为空。"""
        ...

    async def lock_tool(self, tool_id: str) -> InstalledToolTable | None:
        """SELECT … FOR UPDATE；升级、切换、改配置之前调。"""
        ...

    async def is_name_taken(self, name: str) -> bool:
        """先查一次给出 409；并发的重名由唯一约束兜底（add_tool）。"""
        ...

    async def add_tool(
        self,
        tool: InstalledToolTable,
        version: ToolPackageVersionTable,
        operations: Sequence[ToolOperationTable],
    ) -> None:
        """一起写。这个包装过了 409 PACKAGE_ALREADY_INSTALLED，重名 409 TOOL_NAME_DUPLICATE。"""
        ...

    async def get_version(self, tool_id: str, version: str) -> ToolPackageVersionTable | None: ...

    async def list_versions(self, tool_id: str) -> list[ToolPackageVersionTable]:
        """保留着的全部版本，后装的在前。"""
        ...

    async def add_version(self, row: ToolPackageVersionTable) -> None: ...

    async def delete_versions(self, rows: Collection[ToolPackageVersionTable]) -> None: ...

    async def lock_operations(self, tool_id: str) -> list[ToolOperationTable]:
        """工具的全部操作行，含已移除的。"""
        ...

    async def add_operations(self, rows: Sequence[ToolOperationTable]) -> None: ...

    async def lock_tool_bindings(self, tool_id: str) -> list[ToolBindingTable]:
        """工具的全部绑定。清理绑定上的配置之前调，和改绑定互斥。"""
        ...

    async def list_unused_archives(self, object_keys: Collection[str]) -> list[str]:
        """这些制品里没有版本引用的。要先取到 lock_package。"""
        ...


class SqlPackageStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_package(self, package_id: str) -> None:
        key = func.hashtextextended(f"{_LOCK_PREFIX}:{package_id}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    async def get_sync_state(self) -> StoreSyncStateTable | None:
        return await self._session.get(StoreSyncStateTable, SYNC_STATE_ID, populate_existing=True)

    async def get_store_package(self, package_id: str) -> StorePackageTable | None:
        return await self._session.get(StorePackageTable, package_id, populate_existing=True)

    async def get_store_version(
        self, package_id: str, version: str
    ) -> StorePackageVersionTable | None:
        return await self._session.get(_SV, (package_id, version), populate_existing=True)

    async def lock_store_version(
        self, package_id: str, version: str
    ) -> StorePackageVersionTable | None:
        stmt = (
            select(_SV)
            .where(_SV.package_id == package_id, _SV.version == version)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_store_versions(self, package_id: str) -> list[StorePackageVersionTable]:
        stmt = select(_SV).where(_SV.package_id == package_id)
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_installed(self, package_id: str) -> InstalledToolTable | None:
        stmt = (
            select(_T).where(_T.package_id == package_id).execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def lock_tool(self, tool_id: str) -> InstalledToolTable | None:
        return await lock_tool(self._session, tool_id)

    async def is_name_taken(self, name: str) -> bool:
        return await is_name_taken(self._session, name)

    async def add_tool(
        self,
        tool: InstalledToolTable,
        version: ToolPackageVersionTable,
        operations: Sequence[ToolOperationTable],
    ) -> None:
        errors = {
            PACKAGE_ID_CONSTRAINT: lambda: install_blocked(InstallBlock.PACKAGE_ALREADY_INSTALLED),
            TOOL_NAME_CONSTRAINT: tool_name_duplicate,
        }
        try:
            async with self._session.begin_nested():
                self._session.add(tool)
                # 没有声明 relationship，先写工具再写引用它的行，外键才找得到
                await self._session.flush()
                self._session.add_all([version, *operations])
                await self._session.flush()
        except IntegrityError as exc:
            error = translate_unique_violation(exc, errors)
            if error is None:
                raise
            raise error from exc

    async def get_version(self, tool_id: str, version: str) -> ToolPackageVersionTable | None:
        stmt = (
            select(_V)
            .where(_V.tool_id == tool_id, _V.version == version)
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_versions(self, tool_id: str) -> list[ToolPackageVersionTable]:
        stmt = _versions_of(tool_id).execution_options(populate_existing=True)
        return list((await self._session.execute(stmt)).scalars().all())

    async def add_version(self, row: ToolPackageVersionTable) -> None:
        self._session.add(row)
        await self._session.flush()

    async def delete_versions(self, rows: Collection[ToolPackageVersionTable]) -> None:
        await self._session.execute(delete(_V).where(_V.id.in_([row.id for row in rows])))

    async def lock_operations(self, tool_id: str) -> list[ToolOperationTable]:
        return await lock_operations(self._session, tool_id)

    async def add_operations(self, rows: Sequence[ToolOperationTable]) -> None:
        self._session.add_all(rows)
        await self._session.flush()

    async def lock_tool_bindings(self, tool_id: str) -> list[ToolBindingTable]:
        stmt = (
            select(_B)
            .where(_B.tool_id == tool_id)
            .order_by(_B.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def list_unused_archives(self, object_keys: Collection[str]) -> list[str]:
        keys = sorted(set(object_keys))
        stmt = select(_V.object_key).where(_V.object_key.in_(keys))
        used = set((await self._session.execute(stmt)).scalars().all())
        return [key for key in keys if key not in used]
