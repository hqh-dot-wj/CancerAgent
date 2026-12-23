"""从仓库装的工具和版本的内存仓储（app/toolhub/repo/packages.py 的 PackageStore）。

数据在 ToolhubMemory 里，和别的内存仓储共用。行为和 SQL 实现一致的部分由
tests/helpers/toolhub_package_contract.py 钉住；咨询锁、行锁在这里什么也不做，取过的包锁记在
ToolhubMemory.package_locks 里。
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING

from app.toolhub.enums import InstallBlock
from app.toolhub.errors import tool_name_duplicate
from app.toolhub.package_errors import install_blocked
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.store_tables import (
    StorePackageTable,
    StorePackageVersionTable,
    StoreSyncStateTable,
)
from app.toolhub.tables import InstalledToolTable, ToolBindingTable, ToolOperationTable

if TYPE_CHECKING:
    from tests.helpers.toolhub_admin_memory import ToolhubMemory


class MemoryPackageStore:
    def __init__(self, memory: ToolhubMemory) -> None:
        self._m = memory

    async def lock_package(self, package_id: str) -> None:
        self._m.package_locks.append(package_id)

    async def get_sync_state(self) -> StoreSyncStateTable | None:
        return self._m.sync_state

    async def get_store_package(self, package_id: str) -> StorePackageTable | None:
        return self._m.store_packages.get(package_id)

    async def get_store_version(
        self, package_id: str, version: str
    ) -> StorePackageVersionTable | None:
        return self._m.store_versions.get((package_id, version))

    async def lock_store_version(
        self, package_id: str, version: str
    ) -> StorePackageVersionTable | None:
        return await self.get_store_version(package_id, version)

    async def list_store_versions(self, package_id: str) -> list[StorePackageVersionTable]:
        return [row for row in self._m.store_versions.values() if row.package_id == package_id]

    async def get_installed(self, package_id: str) -> InstalledToolTable | None:
        return next(
            (tool for tool in self._m.tools.values() if tool.package_id == package_id), None
        )

    async def lock_tool(self, tool_id: str) -> InstalledToolTable | None:
        return self._m.tools.get(tool_id)

    async def is_name_taken(self, name: str) -> bool:
        return any(tool.name == name for tool in self._m.tools.values())

    async def add_tool(
        self,
        tool: InstalledToolTable,
        version: ToolPackageVersionTable,
        operations: Sequence[ToolOperationTable],
    ) -> None:
        if await self.get_installed(str(tool.package_id)) is not None:
            raise install_blocked(InstallBlock.PACKAGE_ALREADY_INSTALLED)
        if await self.is_name_taken(tool.name):
            raise tool_name_duplicate()
        self._m.tools[tool.id] = tool
        await self.add_version(version)
        await self.add_operations(operations)

    def _versions(self, tool_id: str) -> list[ToolPackageVersionTable]:
        return [row for row in self._m.package_versions.values() if row.tool_id == tool_id]

    async def get_version(self, tool_id: str, version: str) -> ToolPackageVersionTable | None:
        return next((row for row in self._versions(tool_id) if row.version == version), None)

    async def list_versions(self, tool_id: str) -> list[ToolPackageVersionTable]:
        rows = self._versions(tool_id)
        return sorted(rows, key=lambda row: (row.installed_at, row.id), reverse=True)

    async def add_version(self, row: ToolPackageVersionTable) -> None:
        for other in self._versions(row.tool_id):
            assert other.version != row.version, f"版本重复：{row.version}"
            assert {other.status, row.status} != {"current"}, "一个工具只能有一个当前版本"
        self._m.package_versions[row.id] = row

    async def delete_versions(self, rows: Collection[ToolPackageVersionTable]) -> None:
        for row in rows:
            del self._m.package_versions[row.id]

    async def lock_operations(self, tool_id: str) -> list[ToolOperationTable]:
        return [row for row in self._m.operations if row.tool_id == tool_id]

    async def add_operations(self, rows: Sequence[ToolOperationTable]) -> None:
        taken = {(row.tool_id, row.name) for row in self._m.operations}
        for row in rows:
            assert (row.tool_id, row.name) not in taken, f"操作重复：{row.name}"
        self._m.operations.extend(rows)

    async def lock_tool_bindings(self, tool_id: str) -> list[ToolBindingTable]:
        rows = [row for row in self._m.bindings.values() if row.tool_id == tool_id]
        return sorted(rows, key=lambda row: row.id)

    async def list_unused_archives(self, object_keys: Collection[str]) -> list[str]:
        used = {row.object_key for row in self._m.package_versions.values()}
        return sorted(set(object_keys) - used)
