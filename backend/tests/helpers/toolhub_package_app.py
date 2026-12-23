"""装包、升级、配置这些接口的单测场景（不连数据库）：toolhub_admin_app 加上假的端口。

async with package_scene(test_settings) as scene:
    scene.publish(function_package())             # 目录里有，仓库里能下载
    response = await scene.install(package)
    installed = scene.seed(package, status=…)     # 不经接口，直接当作装好了
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.tables import InstalledToolTable, ToolOperationTable
from tests.helpers.agentpkg import SamplePackage, catalog_rows, sync_state
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, ToolhubAdminApp, build_toolhub_admin_app
from tests.helpers.toolhub_admin_memory import ToolhubMemory
from tests.helpers.toolhub_package_support import (
    FakePorts,
    InstalledPackage,
    installed_package,
    package_version,
)

TOOLS = f"{API}/tools"
INSTALL = ("tool.read", "tool.manage", "tool.install")


@dataclass
class PackageScene:
    harness: ToolhubAdminApp
    ports: FakePorts
    admin: LoggedIn

    @property
    def memory(self) -> ToolhubMemory:
        return self.harness.memory

    def publish(self, *packages: SamplePackage, **columns: Any) -> None:
        """同一个包的几个版本：目录里已发布，仓库里能下载。columns 覆盖 store_package 的列。"""
        self.memory.add_catalog(*catalog_rows(*packages, **columns))
        self.ports.publish(*packages)

    def seed(
        self, package: SamplePackage, *, installed_at: datetime | None = None, **columns: Any
    ) -> InstalledPackage:
        """直接当作装好了，制品也在。columns 覆盖工具的列，默认是启用的。"""
        installed = installed_package(package, installed_at=installed_at, **columns)
        self.memory.add_tool(installed.tool, *installed.operations)
        self._keep(installed.version, package)
        return installed

    def keep(
        self, tool: InstalledToolTable, package: SamplePackage, **values: Any
    ) -> ToolPackageVersionTable:
        """工具保留着的另一个版本，values 同 package_version。"""
        row = package_version(tool, package, **values)
        self._keep(row, package)
        return row

    def _keep(self, row: ToolPackageVersionTable, package: SamplePackage) -> None:
        self.memory.package_versions[row.id] = row
        self.ports.archives.objects[row.object_key] = package.data

    def disable_store(self) -> None:
        """改成没启用仓库：没有仓库客户端，同步过的目录还留着。"""
        self.harness.iam.settings.toolhub_store_enabled = False
        self.harness.app.state.toolhub_packages = self.ports.ports(store_enabled=False)

    async def install(
        self, package: SamplePackage, *, headers: Mapping[str, str] | None = None, **fields: Any
    ) -> httpx.Response:
        body = package.install_body(**fields)
        return await self.admin.client.post(f"{TOOLS}/install", json=body, headers=headers)

    async def upgrade(self, tool_id: str, package: SamplePackage, **fields: Any) -> httpx.Response:
        return await self._change(tool_id, "upgrade", package, fields)

    async def activate(self, tool_id: str, package: SamplePackage, **fields: Any) -> httpx.Response:
        return await self._change(tool_id, "activate", package, fields)

    async def _change(
        self, tool_id: str, action: str, package: SamplePackage, fields: Mapping[str, Any]
    ) -> httpx.Response:
        body = package.change_body() | dict(fields)
        return await self.admin.client.post(f"{TOOLS}/{tool_id}/package/{action}", json=body)

    # ------------------------------------------------------------ 看结果

    def versions(self, tool_id: str) -> dict[str, str]:
        """版本号 → 状态。"""
        rows = self.memory.package_versions.values()
        return {row.version: row.status for row in rows if row.tool_id == tool_id}

    def operations(self, tool_id: str) -> dict[str, ToolOperationTable]:
        return {row.name: row for row in self.memory.operations if row.tool_id == tool_id}

    def failures(self) -> list[tuple[str, str | None]]:
        """失败审计的动作和错误码。"""
        rows = self.harness.audit.detached_rows
        return [(row.action, row.error_code) for row in rows if row.outcome == "failure"]

    def successes(self, action: str) -> list[AuditLogTable]:
        return [row for row in self.harness.audit.rows if row.action == action]


@asynccontextmanager
async def package_scene(settings: Settings) -> AsyncIterator[PackageScene]:
    enabled = settings.model_copy(update={"toolhub_store_enabled": True})
    async with build_toolhub_admin_app(enabled) as harness:
        ports = FakePorts()
        harness.app.state.toolhub_packages = ports.ports()
        harness.memory.sync_state = sync_state()
        admin = await harness.iam.login_as("admin", permissions=INSTALL)
        yield PackageScene(harness, ports, admin)
