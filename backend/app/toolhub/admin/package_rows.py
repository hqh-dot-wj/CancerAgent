"""把检查过的包写成工具、版本和操作行（docs/design/store-v1.md 7.1）。不读库。

- 安装和换版本就是复核：操作恒为 approved，approved_by 是操作的管理员，不能单独复核、开关；
- 新版本里没有的操作标成 removed，行还留着，写法同 MCP 同步（admin/sync.py）：引用它的绑定照现有
  规则报问题，以后的版本又有了就恢复；
- 技能的 SKILL.md 和文件列表存在版本行上，文件的路径相对技能目录。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.core.utils.ids import new_prefixed_id
from app.toolhub.enums import (
    AuthKind,
    CredentialMode,
    PackageVersionStatus,
    ReviewStatus,
    SideEffectSource,
    SyncStatus,
    ToolSource,
    ToolStatus,
)
from app.toolhub.function_rules import required_config_names
from app.toolhub.mcp.discovery import definition_hash
from app.toolhub.package_tables import PACKAGE_VERSION_ID_PREFIX, ToolPackageVersionTable
from app.toolhub.packages.archives import archive_object_key
from app.toolhub.packages.manifests import config_schema_of, timeout_limit_ms
from app.toolhub.packages.operations import PackageOperation, package_operations
from app.toolhub.packages.rules import InspectedPackage
from app.toolhub.packages.rules.content import SKILLS_DIRECTORY
from app.toolhub.tables import (
    MAX_CONCURRENCY_DEFAULT,
    RATE_LIMIT_DEFAULT,
    TOOL_ID_PREFIX,
    TOOL_NAME_MAX_LENGTH,
    InstalledToolTable,
    ToolOperationTable,
)

__all__ = [
    "OperationChanges",
    "Operator",
    "default_tool_name",
    "new_tool",
    "new_version",
    "rewrite_operations",
    "skill_root",
]


@dataclass(frozen=True, slots=True)
class Operator:
    """谁在什么时候装的、换的。"""

    user_id: str
    at: datetime


def default_tool_name(display_name: str) -> str:
    """包的显示名最多 64 个字，工具名最多 50 个。"""
    return display_name[:TOOL_NAME_MAX_LENGTH].strip()


def new_tool(package: InspectedPackage, name: str, by: Operator) -> InstalledToolTable:
    """默认停用，填好配置再启用。全部列都写明：内存实现和响应直接读这些列。"""
    manifest = package.facts.manifest
    return InstalledToolTable(
        id=new_prefixed_id(TOOL_ID_PREFIX),
        name=name,
        description=package.identity.summary,
        type=package.identity.type,
        source=ToolSource.STORE.value,
        status=ToolStatus.DISABLED.value,
        auth_kind=AuthKind.NONE.value,
        auth_header_names=[],
        credential_mode=CredentialMode.SHARED.value,
        timeout_ms=timeout_limit_ms(manifest),
        max_concurrency=MAX_CONCURRENCY_DEFAULT,
        rate_limit_per_minute=RATE_LIMIT_DEFAULT,
        sync_status=SyncStatus.OK.value,
        sync_warnings=[],
        sync_failures=0,
        package_id=package.identity.package_id,
        package_version=package.identity.version,
        sha256=package.sha256,
        manifest=manifest,
        config={},
        secret_hints={},
        required_config=required_config_names(config_schema_of(manifest)),
        created_by=by.user_id,
        version=1,
        created_at=by.at,
        updated_at=by.at,
    )


def skill_root(name: str) -> str:
    """技能目录在包里的位置，以 / 结尾。"""
    return f"{SKILLS_DIRECTORY}/{name}/"


def _skill(package: InspectedPackage) -> dict[str, Any] | None:
    skill = package.skill
    if skill is None:
        return None
    prefix = skill_root(skill.name)
    return {
        "name": skill.name,
        "description": skill.description,
        "body": skill.body,
        "license": skill.license,
        "compatibility": skill.compatibility,
        "metadata": dict(skill.metadata),
        "allowed_tools": skill.allowed_tools,
        "files": [
            {"path": file.path.removeprefix(prefix), "size": file.size, "is_text": file.is_text}
            for file in package.files
            if file.path.startswith(prefix)
        ],
    }


def new_version(tool_id: str, package: InspectedPackage, by: Operator) -> ToolPackageVersionTable:
    identity, facts = package.identity, package.facts
    version_id = new_prefixed_id(PACKAGE_VERSION_ID_PREFIX)
    return ToolPackageVersionTable(
        id=version_id,
        tool_id=tool_id,
        package_id=identity.package_id,
        version=identity.version,
        sha256=package.sha256,
        size=package.size,
        object_key=archive_object_key(identity.package_id, identity.version, version_id),
        manifest=facts.manifest,
        risk=facts.risk,
        permissions=facts.permissions,
        permissions_sha256=facts.permissions_sha256,
        skill=_skill(package),
        status=PackageVersionStatus.CURRENT.value,
        installed_by=by.user_id,
        installed_at=by.at,
    )


# ---------------------------------------------------------------- 操作


@dataclass(frozen=True, slots=True)
class OperationChanges:
    """操作名，都按名字排。定义或者副作用变了算 changed；去掉又回来的算 added。"""

    added: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()

    def summary(self) -> dict[str, list[str]]:
        return {
            "added": list(self.added),
            "changed": list(self.changed),
            "removed": list(self.removed),
        }


def _write(row: ToolOperationTable, operation: PackageOperation, by: Operator) -> None:
    digest = definition_hash(operation.definition)
    row.position = operation.position
    row.current_definition = operation.definition
    row.current_hash = digest
    row.approved_definition = operation.definition
    row.approved_hash = digest
    row.review_status = ReviewStatus.APPROVED.value
    row.approved_by = by.user_id
    row.approved_at = by.at
    row.side_effect = operation.side_effect
    row.side_effect_source = SideEffectSource.ADMIN.value
    row.enabled = True
    row.last_seen_at = by.at


def _new_row(tool_id: str, operation: PackageOperation, by: Operator) -> ToolOperationTable:
    row = ToolOperationTable(tool_id=tool_id, name=operation.name, warnings=[], first_seen_at=by.at)
    _write(row, operation, by)
    return row


def _state(row: ToolOperationTable) -> tuple[str, bool]:
    return row.current_hash, row.side_effect


def _is_removed(row: ToolOperationTable) -> bool:
    return row.review_status == ReviewStatus.REMOVED.value


def rewrite_operations(
    tool_id: str, manifest: Mapping[str, Any], rows: Sequence[ToolOperationTable], by: Operator
) -> tuple[list[ToolOperationTable], OperationChanges]:
    """按清单改写已有的行，返回要新加的行和变化。"""
    existing = {row.name: row for row in rows}
    listed = {operation.name: operation for operation in package_operations(manifest)}
    before = {name: _state(row) for name, row in existing.items() if not _is_removed(row)}
    for name in listed.keys() & existing.keys():
        _write(existing[name], listed[name], by)
    gone = before.keys() - listed.keys()
    for name in gone:
        existing[name].review_status = ReviewStatus.REMOVED.value
    changed = [
        name for name in before.keys() & listed.keys() if _state(existing[name]) != before[name]
    ]
    new_rows = [
        _new_row(tool_id, operation, by)
        for name, operation in listed.items()
        if name not in existing
    ]
    changes = OperationChanges(
        added=tuple(sorted(listed.keys() - before.keys())),
        changed=tuple(sorted(changed)),
        removed=tuple(sorted(gone)),
    )
    return new_rows, changes
