"""工具接口的响应：详情、列表项、连接测试的预览、引用页签（docs/design/toolhub-v1.md 9.2，归 B1）。

地址只给 server_origin 和 server_url_hint，凭据只给 {kind, header_names, hint}。my_actions 一次
批量算（同一类资源只查一次授权表），操作数一次分组查询。

函数工具的详情另带 function（当前版本和工具级的配置，admin/function_views.py），读都经 stores：
单测换成内存实现也能组出来。函数工具没有地址、认证和同步，这几项为空或取默认值。从仓库装的带
package（admin/package_views.py），不带 function。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from app.iam.permissions import ResourceType
from app.iam.resource_deps import batch_allowed_actions
from app.iam.resources import ResourceRef
from app.toolhub.admin.context import AdminContext
from app.toolhub.admin.function_views import function_summary
from app.toolhub.admin.operation_views import annotations_of
from app.toolhub.admin.package_views import package_summary
from app.toolhub.enums import (
    AuthKind,
    CredentialMode,
    ReviewStatus,
    SyncStatus,
    ToolSource,
    ToolStatus,
    ToolType,
)
from app.toolhub.mcp.discovery import NormalizedOperation, ToolListing
from app.toolhub.packages.versions import is_newer
from app.toolhub.repo.store import latest_store_versions
from app.toolhub.repo.tools import OperationCounts, count_operations
from app.toolhub.schemas.common import ServerInfoOut, ToolhubWarning, row_etag
from app.toolhub.schemas.function_config import FunctionToolOut
from app.toolhub.schemas.package_summary import PackageToolOut
from app.toolhub.schemas.tools import (
    ConnectionTestOut,
    OperationPreviewOut,
    ToolAuthOut,
    ToolListItem,
    ToolOut,
    ToolUsableItem,
)
from app.toolhub.tables import InstalledToolTable, ToolOperationTable

__all__ = [
    "connection_test_out",
    "function_tool_out",
    "package_tool_out",
    "tool_etag",
    "tool_list_items",
    "tool_out",
    "tool_ref",
    "tool_usable_items",
    "tool_views",
    "warnings_out",
]

_NO_COUNTS = OperationCounts()
_PENDING = frozenset({ReviewStatus.PENDING.value, ReviewStatus.CHANGED.value})


def tool_etag(row: InstalledToolTable) -> str:
    return row_etag(InstalledToolTable.__tablename__, row.id, row.version)


def tool_ref(row: InstalledToolTable) -> ResourceRef:
    return ResourceRef(ResourceType.TOOL, row.id, owner_id=None, name=row.name)


def warnings_out(raw: Sequence[Mapping[str, Any]]) -> list[ToolhubWarning]:
    """库里的提示转成响应；认不出的（以后加了新的 code 又回退了代码）跳过。"""
    shown: list[ToolhubWarning] = []
    for item in raw:
        try:
            shown.append(ToolhubWarning.model_validate(item))
        except ValidationError:
            continue
    return shown


def _server_info(raw: Mapping[str, Any] | None) -> ServerInfoOut | None:
    return ServerInfoOut.model_validate(raw) if raw else None


def _tool_out(
    row: InstalledToolTable,
    counts: OperationCounts,
    actions: frozenset[str],
    *,
    function: FunctionToolOut | None = None,
    package: PackageToolOut | None = None,
) -> ToolOut:
    return ToolOut(
        id=row.id,
        name=row.name,
        description=row.description,
        type=ToolType(row.type),
        source=ToolSource(row.source),
        status=ToolStatus(row.status),
        server_origin=row.server_origin,
        server_url_hint=row.server_url_hint,
        auth=ToolAuthOut(
            kind=AuthKind(row.auth_kind),
            header_names=row.auth_header_names,
            hint=row.secret_hint,
        ),
        credential_mode=CredentialMode(row.credential_mode),
        protocol_version=row.protocol_version,
        server_info=_server_info(row.server_info),
        timeout_ms=row.timeout_ms,
        max_concurrency=row.max_concurrency,
        rate_limit_per_minute=row.rate_limit_per_minute,
        operation_count=counts.usable,
        pending_review_count=counts.pending,
        sync_status=SyncStatus(row.sync_status),
        sync_warnings=warnings_out(row.sync_warnings),
        last_synced_at=row.last_synced_at,
        next_sync_at=row.next_sync_at,
        last_sync_error=row.last_sync_error,
        last_call_error=row.last_call_error,
        last_call_error_at=row.last_call_error_at,
        created_by=row.created_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
        my_actions=sorted(actions),
        etag=tool_etag(row),
        function=function,
        package=package,
    )


async def _actions(
    ctx: AdminContext, rows: Sequence[InstalledToolTable]
) -> dict[str, frozenset[str]]:
    return await batch_allowed_actions(ctx.principal, ctx.iam, [tool_ref(row) for row in rows])


async def tool_views(
    ctx: AdminContext, rows: Sequence[InstalledToolTable]
) -> tuple[dict[str, OperationCounts], dict[str, frozenset[str]]]:
    counts = await count_operations(ctx.session, [row.id for row in rows])
    return counts, await _actions(ctx, rows)


async def tool_out(ctx: AdminContext, row: InstalledToolTable) -> ToolOut:
    if row.source == ToolSource.STORE:
        return await package_tool_out(ctx, row)
    if row.type == ToolType.FUNCTION:
        return await function_tool_out(ctx, row)
    counts, actions = await tool_views(ctx, [row])
    return _tool_out(row, counts.get(row.id, _NO_COUNTS), actions.get(row.id, frozenset()))


def _counts(rows: Sequence[ToolOperationTable]) -> OperationCounts:
    usable = [row for row in rows if row.enabled and row.review_status == ReviewStatus.APPROVED]
    pending = [row for row in rows if row.enabled and row.review_status in _PENDING]
    return OperationCounts(usable=len(usable), pending=len(pending))


async def function_tool_out(ctx: AdminContext, row: InstalledToolTable) -> ToolOut:
    """函数工具的详情：操作（至多一个）和 function 都经 stores 读。"""
    operations = await ctx.stores.operations.list_operations([row.id])
    actions = await _actions(ctx, [row])
    summary = await function_summary(ctx, row)
    allowed = actions.get(row.id, frozenset())
    return _tool_out(row, _counts(operations), allowed, function=summary)


async def package_tool_out(ctx: AdminContext, row: InstalledToolTable) -> ToolOut:
    """从仓库装的工具的详情：操作经 stores 读，包的摘要在 package_views.py。"""
    operations = await ctx.stores.operations.list_operations([row.id])
    actions = await _actions(ctx, [row])
    summary = await package_summary(ctx, row)
    allowed = actions.get(row.id, frozenset())
    return _tool_out(row, _counts(operations), allowed, package=summary)


def _usable_fields(
    row: InstalledToolTable, counts: OperationCounts, actions: frozenset[str]
) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "type": ToolType(row.type),
        "status": ToolStatus(row.status),
        "credential_mode": CredentialMode(row.credential_mode),
        "auth_kind": AuthKind(row.auth_kind),
        "auth_header_names": row.auth_header_names,
        "operation_count": counts.usable,
        "my_actions": sorted(actions),
    }


async def tool_usable_items(
    ctx: AdminContext, rows: Sequence[InstalledToolTable]
) -> list[ToolUsableItem]:
    counts, actions = await tool_views(ctx, rows)
    return [
        ToolUsableItem(
            **_usable_fields(row, counts.get(row.id, _NO_COUNTS), actions.get(row.id, frozenset()))
        )
        for row in rows
    ]


async def _outdated(ctx: AdminContext, rows: Sequence[InstalledToolTable]) -> set[str]:
    """仓库里有更高正式版的工具 ID；没启用仓库时升级不了，一个都不标。"""
    if not ctx.settings.toolhub_store_enabled:
        return set()
    installed = {row.package_id: row for row in rows if row.source == ToolSource.STORE}
    latest = await latest_store_versions(ctx.session, [key for key in installed if key])
    return {
        installed[package_id].id
        for package_id, version in latest.items()
        if is_newer(version, str(installed[package_id].package_version))
    }


async def tool_list_items(
    ctx: AdminContext, rows: Sequence[InstalledToolTable]
) -> list[ToolListItem]:
    counts, actions = await tool_views(ctx, rows)
    outdated = await _outdated(ctx, rows)
    items: list[ToolListItem] = []
    for row in rows:
        row_counts = counts.get(row.id, _NO_COUNTS)
        fields = _usable_fields(row, row_counts, actions.get(row.id, frozenset()))
        items.append(
            ToolListItem(
                **fields,
                source=ToolSource(row.source),
                update_available=row.id in outdated,
                server_origin=row.server_origin,
                pending_review_count=row_counts.pending,
                sync_status=SyncStatus(row.sync_status),
                last_synced_at=row.last_synced_at,
            )
        )
    return items


# ---------------------------------------------------------------- 连接测试


def _preview(operation: NormalizedOperation) -> OperationPreviewOut:
    definition = operation.definition
    output_schema = definition.get("outputSchema")
    return OperationPreviewOut(
        name=operation.name,
        title=definition.get("title"),
        description=definition.get("description"),
        input_schema=definition["inputSchema"],
        output_schema=output_schema if isinstance(output_schema, dict) else None,
        annotations=annotations_of(definition),
        definition_hash=operation.definition_hash,
        side_effect=operation.side_effect,
        warnings=warnings_out(operation.warnings),
    )


def connection_test_out(
    protocol_version: str, server_info: Mapping[str, Any] | None, listing: ToolListing
) -> ConnectionTestOut:
    return ConnectionTestOut(
        protocol_version=protocol_version,
        server_info=_server_info(server_info),
        operations=[_preview(operation) for operation in listing.operations],
        warnings=warnings_out(listing.warnings),
    )
