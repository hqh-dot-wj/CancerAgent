"""装包、升级、切换的测试共用的替身和数据（docs/design/store-v1.md 第 7 节）。包用 agentpkg.py 造。

- FakePorts：仓库、运行环境、对象存储的替身，挂到 app.state.toolhub_packages 上用 ports()；
- installed_package：装好的包在库里的行，用平台装包时的同一套代码写，内存仓储和真实库都能用；
- 执行侧的替身在 toolhub_package_fakes.py。
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.core.utils import utcnow
from app.toolhub.admin.package_rows import Operator, new_tool, new_version, rewrite_operations
from app.toolhub.enums import PackageVersionStatus, ToolStatus
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.packages.ports import (
    ArchiveUnavailableError,
    PackagePorts,
    RuntimeEnvironment,
    TargetInvalidError,
)
from app.toolhub.packages.rules import inspect_package
from app.toolhub.tables import InstalledToolTable, ToolOperationTable
from tests.helpers.agentpkg import SamplePackage
from tests.helpers.toolhub_admin_seed import ADMIN_ID

PYTHON = RuntimeEnvironment(
    name="python-3.13",
    python_version="3.13.9",
    distributions={"httpx": "0.28.1", "pyyaml": "6.0.3"},
)


# ---------------------------------------------------------------- 外部依赖的替身


@dataclass
class FakeStore:
    """仓库：目标路径到内容。failure 不为空时下载抛它；on_fetch 在给出内容之前执行，用来模拟下载
    期间别人改了目录。"""

    targets: dict[str, bytes] = field(default_factory=dict)
    failure: Exception | None = None
    on_fetch: Callable[[], Awaitable[None]] | None = None
    fetched: list[str] = field(default_factory=list)

    async def fetch_target(self, path: str, *, max_bytes: int) -> bytes:
        self.fetched.append(path)
        if self.on_fetch is not None:
            await self.on_fetch()
        if self.failure is not None:
            raise self.failure
        data = self.targets.get(path)
        if data is None or len(data) > max_bytes:
            raise TargetInvalidError("信任的元数据里没有这个文件")
        return data


@dataclass
class FakeRuntimes:
    items: tuple[RuntimeEnvironment, ...] = (PYTHON,)
    failure: Exception | None = None

    async def environments(self) -> tuple[RuntimeEnvironment, ...]:
        if self.failure is not None:
            raise self.failure
        return self.items


@dataclass
class FakeArchives:
    """对象存储里的制品。save_failure：东西写进去了才报错；delete_failure：删不掉。"""

    objects: dict[str, bytes] = field(default_factory=dict)
    save_failure: Exception | None = None
    delete_failure: Exception | None = None

    async def save(self, key: str, data: bytes) -> None:
        self.objects[key] = data
        if self.save_failure is not None:
            raise self.save_failure

    async def read(self, key: str, sha256: str) -> bytes:
        data = self.objects.get(key)
        if data is None or hashlib.sha256(data).hexdigest() != sha256:
            raise ArchiveUnavailableError("没有这个制品，或者内容不符")
        return data

    async def delete(self, keys: Sequence[str]) -> None:
        if self.delete_failure is not None:
            raise self.delete_failure
        for key in keys:
            self.objects.pop(key, None)


@dataclass
class FakePorts:
    store: FakeStore = field(default_factory=FakeStore)
    runtimes: FakeRuntimes = field(default_factory=FakeRuntimes)
    archives: FakeArchives = field(default_factory=FakeArchives)

    def publish(self, *packages: SamplePackage) -> None:
        """放进仓库；目录里的行另外用 agentpkg.catalog_rows 造。"""
        for package in packages:
            self.store.targets[package.target_path] = package.data

    def ports(self, *, store_enabled: bool = True) -> PackagePorts:
        return PackagePorts(
            store=self.store if store_enabled else None,
            runtimes=self.runtimes,
            archives=self.archives,
        )


# ---------------------------------------------------------------- 装好的包


@dataclass(frozen=True)
class InstalledPackage:
    tool: InstalledToolTable
    version: ToolPackageVersionTable
    operations: list[ToolOperationTable]

    @property
    def rows(self) -> list[object]:
        """工具以外的行：真实库里要先写工具，外键才找得到。"""
        return [self.version, *self.operations]


def package_version(
    tool: InstalledToolTable,
    package: SamplePackage,
    *,
    status: PackageVersionStatus = PackageVersionStatus.RETAINED,
    installed_at: datetime | None = None,
) -> ToolPackageVersionTable:
    """工具保留着的另一个版本。"""
    by = Operator(ADMIN_ID, installed_at or utcnow())
    row = new_version(tool.id, inspect_package(package.data), by)
    row.status = status.value
    return row


def installed_package(
    package: SamplePackage, *, installed_at: datetime | None = None, **columns: Any
) -> InstalledPackage:
    """默认是启用的。columns 覆盖工具的列；制品要另外放进对象存储。"""
    by = Operator(ADMIN_ID, installed_at or utcnow())
    inspected = inspect_package(package.data)
    tool = new_tool(inspected, columns.pop("name", inspected.identity.display_name), by)
    for name, value in {"status": ToolStatus.ENABLED.value, **columns}.items():
        setattr(tool, name, value)
    version = new_version(tool.id, inspected, by)
    operations, _ = rewrite_operations(tool.id, version.manifest, [], by)
    return InstalledPackage(tool, version, operations)
