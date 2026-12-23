"""调用从仓库装的包（docs/design/store-v1.md 第 7、9 节）时测试用的数据和替身，归 P2b。包用
agentpkg.py 造。

- installed_rows：装好的包在库里的行，列的写法同安装，内存仓储和真实库都能用；制品要另外放进对象
  存储；
- PackageWorld：FunctionWorld 加上已安装的包，install、bind 相当于安装、绑定，制品放在 storage 里；
- PackageRepo：FunctionRepo 加 load_package_version，语义同 repo/execution.py；
- build_package_harness：同 build_function_harness，对象存储是 world.storage，制品经真的
  ObjectArchives 读。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.core.config import Settings
from app.core.utils import new_prefixed_id, utcnow
from app.toolhub.enums import CredentialMode, PackageVersionStatus, ToolSource, ToolType
from app.toolhub.execution.rows import PackageVersionRow
from app.toolhub.function_rules import required_config_names
from app.toolhub.package_tables import PACKAGE_VERSION_ID_PREFIX, ToolPackageVersionTable
from app.toolhub.packages.archives import archive_object_key
from app.toolhub.packages.operations import package_operations
from app.toolhub.tables import InstalledToolTable, ToolBindingTable, ToolOperationTable
from tests.helpers.agentpkg import SamplePackage
from tests.helpers.knowledge_fakes import FakeObjectStorage
from tests.helpers.toolhub_admin_seed import ADMIN_ID, make_operation, make_tool
from tests.helpers.toolhub_function_fakes import (
    FunctionHarness,
    FunctionRepo,
    FunctionWorld,
    Reply,
    build_function_harness,
    function_columns,
    set_secrets,
)

_MS_PER_SECOND = 1000


@dataclass(frozen=True)
class InstalledRows:
    tool: InstalledToolTable
    operations: list[ToolOperationTable]
    version: ToolPackageVersionTable


def version_row(tool: InstalledToolTable, package: SamplePackage) -> ToolPackageVersionTable:
    version_id = new_prefixed_id(PACKAGE_VERSION_ID_PREFIX)
    return ToolPackageVersionTable(
        id=version_id,
        tool_id=tool.id,
        package_id=package.id,
        version=package.version,
        sha256=package.sha256,
        size=package.size,
        object_key=archive_object_key(package.id, package.version, version_id),
        manifest=package.manifest,
        risk=package.risk,
        permissions=package.permissions,
        permissions_sha256=package.permissions_sha256,
        status=PackageVersionStatus.CURRENT.value,
        installed_by=ADMIN_ID,
        installed_at=utcnow(),
    )


def installed_rows(
    package: SamplePackage,
    *,
    config: Mapping[str, Any] | None = None,
    secrets: Mapping[str, str] | None = None,
    mode: CredentialMode = CredentialMode.SHARED,
    **columns: Any,
) -> InstalledRows:
    """装好并启用的包。config、secrets 存在工具上，per_binding 时不用给；columns 覆盖工具的列。"""
    values = function_columns(mode) | {
        "type": package.manifest["type"],
        "source": ToolSource.STORE.value,
        "server_url_enc": None,
        "secret_enc": None,
        "secret_hint": None,
        "package_id": package.id,
        "package_version": package.version,
        "sha256": package.sha256,
        "manifest": package.manifest,
        "config": dict(config or {}),
        "required_config": required_config_names(package.manifest.get("config", {})),
        "timeout_ms": package.permissions["limits"]["timeoutSeconds"] * _MS_PER_SECOND,
    }
    tool = make_tool(**(values | columns))
    set_secrets(tool, secrets or {})
    operations = [
        make_operation(
            tool,
            item.name,
            position=item.position,
            current_definition=item.definition,
            side_effect=item.side_effect,
        )
        for item in package_operations(package.manifest)
    ]
    return InstalledRows(tool, operations, version_row(tool, package))


@dataclass
class PackageWorld(FunctionWorld):
    storage: FakeObjectStorage = field(default_factory=FakeObjectStorage)
    package_versions: dict[tuple[str, str], ToolPackageVersionTable] = field(default_factory=dict)

    def install(self, package: SamplePackage, **values: Any) -> InstalledToolTable:
        """values 同 installed_rows。"""
        rows = installed_rows(package, **values)
        self.tools[rows.tool.id] = rows.tool
        self.operations += rows.operations
        self.add_package_version(rows.tool, package)
        return rows.tool

    def add_package_version(self, tool: InstalledToolTable, package: SamplePackage) -> None:
        """多一个保留的版本；要切过去时再改 tool.package_version。"""
        row = version_row(tool, package)
        self.package_versions[tool.id, package.version] = row
        self.storage.upload(row.object_key, package.data)

    def bind(
        self,
        tool: InstalledToolTable,
        *,
        config: Mapping[str, Any] | None = None,
        secrets: Mapping[str, str] | None = None,
        **columns: Any,
    ) -> ToolBindingTable:
        """函数包启用全部操作；技能整体绑定，没有操作的行。config、secrets 给 per_binding 的。"""
        names = [row.name for row in self.operations if row.tool_id == tool.id]
        enabled = [] if tool.type == ToolType.SKILL else names
        binding = self.add_binding(tool, operations=enabled, **columns)
        binding.config_override = dict(config or {})
        set_secrets(binding, secrets or {})
        return binding


class PackageRepo(FunctionRepo):
    def __init__(self, world: PackageWorld) -> None:
        super().__init__(world)
        self._package_versions = world.package_versions

    async def load_package_version(self, tool_id: str, version: str) -> PackageVersionRow | None:
        row = self._package_versions.get((tool_id, version))
        if row is None:
            return None
        return PackageVersionRow(
            id=row.id,
            tool_id=row.tool_id,
            version=row.version,
            sha256=row.sha256,
            object_key=row.object_key,
            manifest=row.manifest,
            permissions=row.permissions,
        )


def build_package_harness(
    settings: Settings, world: PackageWorld, *replies: Reply, **options: Any
) -> FunctionHarness:
    """options 同 build_function_harness。"""
    return build_function_harness(
        settings, world, *replies, repo=PackageRepo, storage=world.storage, **options
    )
