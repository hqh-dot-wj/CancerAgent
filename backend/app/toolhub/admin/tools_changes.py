"""工具的修改、换连接、启停、删除、手动同步（docs/design/toolhub-v1.md 3.4、9.2、10、11，归 B1）。

- 改设置、换连接、启停都锁住工具行、version 加 1（ETag 跟着变），审计和 outbox toolhub.tool.changed
  与业务在同一个事务里；
- 改 credential_mode 成 shared 时清掉各绑定自带的凭据；per_binding 的工具换了认证方式或请求头名，
  绑定的凭据和新的写法对不上，也一并清掉，绑定补上凭据之前不能调用。都用 repo/bindings.py 的
  clear_binding_credentials，和修改同一个事务，清了几个记进审计摘要；
- 换连接：保存前先连一次（地址 400、连不上 502），用这次取到的列表立刻同步；
- 停用不查引用，响应带受影响的智能体数；删除时任一绑定被当前线上版本引用就 409 TOOL_IN_USE，
  否则连同绑定和授权行一起删；
- 手动同步失败时另开事务记下失败（sync_status = failed，间隔翻倍），再返回 502；
- 函数工具、技能（executor-v1.md 10.4）：改设置、启停、删除同 MCP 工具；换连接、同步是 MCP 专有的，
  409 TOOL_TYPE_MISMATCH。改成 per_binding 清掉工具级的配置和密钥（值改填在各绑定上），改成
  shared 清掉各绑定上的；启用后不排定时同步；
- 从仓库装的工具（store-v1.md 7.1、7.5）：timeout_ms 不能超过包的清单写的上限，超过 400
  PACKAGE_TIMEOUT_EXCEEDED；删除时保留的版本随工具级联删，制品等提交以后再删，删不掉只记日志。
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from prometheus_client import CollectorRegistry
from pydantic import SecretStr
from sqlalchemy.exc import IntegrityError

from app.core.errors import AppError
from app.core.etag import assert_if_match
from app.core.telemetry import TelemetryManager
from app.core.utils import utcnow
from app.toolhub.admin.context import AdminContext, find_references, record_change, toolhub_event
from app.toolhub.admin.function_config import clear_tool_config
from app.toolhub.admin.package_storage import discard_archives
from app.toolhub.admin.sync import SyncChanges, changed_payload, sync_metrics, write_listing
from app.toolhub.admin.sync_runner import (
    OPERATIONS_CHANGED_TOPIC,
    SYNC_ACTION,
    SyncRunnerDeps,
    record_sync_failure,
)
from app.toolhub.admin.tools_connect import (
    Connection,
    connection_from_input,
    encrypt_connection,
    store_connection,
    stored_connection,
)
from app.toolhub.admin.tools_service import (
    TOOL_CHANGED_TOPIC,
    UNIQUE_NAME_CONSTRAINT,
    audited,
    discover_or_fail,
    require_tool,
    tool_changed_payload,
    tool_target,
)
from app.toolhub.admin.tools_views import tool_etag, tool_out
from app.toolhub.enums import AuthKind, CredentialMode, ToolSource, ToolStatus, ToolType
from app.toolhub.errors import (
    credential_mode_mismatch,
    tool_in_use,
    tool_name_duplicate,
    tool_not_found,
    tool_revoked,
    tool_type_mismatch,
)
from app.toolhub.package_errors import package_timeout_exceeded
from app.toolhub.packages.manifests import timeout_limit_ms
from app.toolhub.repo.bindings import clear_binding_credentials
from app.toolhub.repo.tools import (
    delete_tool,
    is_name_taken,
    list_tool_bindings,
    lock_tool,
)
from app.toolhub.resources import delete_tool_grants
from app.toolhub.schemas.tools import (
    ToolConnectionIn,
    ToolDisabledOut,
    ToolOut,
    ToolSyncOut,
    ToolUpdateIn,
)
from app.toolhub.tables import InstalledToolTable

__all__ = [
    "CONNECTION_ACTION",
    "DELETE_ACTION",
    "DISABLE_ACTION",
    "ENABLE_ACTION",
    "UPDATE_ACTION",
    "delete_tool_by_id",
    "disable_tool",
    "enable_tool",
    "sync_tool",
    "update_connection",
    "update_tool",
]

UPDATE_ACTION = "toolhub.tool.update"
CONNECTION_ACTION = "toolhub.tool.connection.update"
ENABLE_ACTION = "toolhub.tool.enable"
DISABLE_ACTION = "toolhub.tool.disable"
DELETE_ACTION = "toolhub.tool.delete"
_UPDATABLE = (
    "name",
    "description",
    "credential_mode",
    "timeout_ms",
    "max_concurrency",
    "rate_limit_per_minute",
)
_NONE_PER_BINDING = "认证方式是 none 的工具只能用 shared"
_MCP_ONLY = "只有 MCP 工具有连接，才能换连接、同步"
MS_PER_SECOND = 1000


def _touch(tool: InstalledToolTable) -> None:
    tool.version += 1
    tool.updated_at = utcnow()


async def _locked(ctx: AdminContext, tool_id: str) -> InstalledToolTable:
    tool = await lock_tool(ctx.session, tool_id)
    if tool is None:
        raise tool_not_found()
    return tool


def _ensure_mcp(tool: InstalledToolTable) -> None:
    if tool.type != ToolType.MCP:
        raise tool_type_mismatch(_MCP_ONLY)


async def _flush(ctx: AdminContext) -> None:
    """并发改成同一个名字时由唯一约束兜底，报 409。"""
    try:
        await ctx.session.flush()
    except IntegrityError as exc:
        if UNIQUE_NAME_CONSTRAINT in str(exc.orig):
            raise tool_name_duplicate() from None
        raise


def _registry(ctx: AdminContext) -> CollectorRegistry | None:
    telemetry = getattr(ctx.request.app.state, "telemetry", None)
    return telemetry.registry if isinstance(telemetry, TelemetryManager) else None


async def _affected_agents(ctx: AdminContext, tool: InstalledToolTable) -> int:
    """当前线上版本用到这个工具任一绑定的智能体数。"""
    bindings = await list_tool_bindings(ctx.session, tool.id)
    if not bindings:
        return 0
    references = await find_references(ctx, binding_ids=[row.id for row in bindings])
    return len({ref.agent_id for ref in references})


# ---------------------------------------------------------------- 改设置


def _plain(value: object) -> object:
    return value.value if isinstance(value, Enum) else value


def _changed_fields(tool: InstalledToolTable, data: ToolUpdateIn) -> dict[str, tuple[Any, Any]]:
    changes: dict[str, tuple[Any, Any]] = {}
    for field in _UPDATABLE:
        if field not in data.model_fields_set:
            continue
        old, new = getattr(tool, field), _plain(getattr(data, field))
        if old != new:
            changes[field] = (old, new)
    return changes


def _to_per_binding(tool: InstalledToolTable) -> dict[str, Any]:
    """MCP 工具配 none 400；函数工具、技能清掉工具级的配置和密钥，摘要里记清了哪几项。"""
    if tool.type != ToolType.MCP:
        cleared = clear_tool_config(tool)
        return {"cleared_tool_config": cleared} if cleared else {}
    if tool.auth_kind == AuthKind.NONE.value:
        raise credential_mode_mismatch(_NONE_PER_BINDING)
    return {}


def _check_timeout(tool: InstalledToolTable, changes: dict[str, tuple[Any, Any]]) -> None:
    """从仓库装的工具，超时只能在包规定的上限以内调。"""
    if tool.source != ToolSource.STORE or "timeout_ms" not in changes:
        return
    limit = timeout_limit_ms(tool.manifest)
    if changes["timeout_ms"][1] > limit:
        raise package_timeout_exceeded(limit // MS_PER_SECOND)


async def _check_update(
    ctx: AdminContext, tool: InstalledToolTable, changes: dict[str, tuple[Any, Any]]
) -> dict[str, Any]:
    """名字重复 409；改 credential_mode 时清掉对不上的凭据、配置，返回要并进审计摘要的几项。"""
    _check_timeout(tool, changes)
    if "name" in changes and await is_name_taken(
        ctx.session, changes["name"][1], exclude_id=tool.id
    ):
        raise tool_name_duplicate()
    mode = changes.get("credential_mode", (None, None))[1]
    if mode == CredentialMode.PER_BINDING.value:
        return _to_per_binding(tool)
    if mode == CredentialMode.SHARED.value:
        cleared = len(await clear_binding_credentials(ctx.session, tool.id))
        return {"cleared_binding_credentials": cleared} if cleared else {}
    return {}


async def update_tool(
    ctx: AdminContext, tool_id: str, data: ToolUpdateIn, *, if_match: str | None
) -> ToolOut:
    tool = await _locked(ctx, tool_id)
    assert_if_match(if_match, tool_etag(tool))
    changes = _changed_fields(tool, data)
    if not changes:
        return await tool_out(ctx, tool)
    async with audited(ctx, toolhub_event(ctx, UPDATE_ACTION, tool_target(tool), {})):
        cleared = await _check_update(ctx, tool, changes)
        for field, (_, new) in changes.items():
            setattr(tool, field, new)
        _touch(tool)
        await _flush(ctx)
    summary: dict[str, Any] = {
        "changes": {field: {"old": old, "new": new} for field, (old, new) in changes.items()},
        **cleared,
    }
    event = toolhub_event(ctx, UPDATE_ACTION, tool_target(tool), summary)
    await record_change(ctx, event, topic=TOOL_CHANGED_TOPIC, payload=tool_changed_payload(tool))
    return await tool_out(ctx, tool)


# ---------------------------------------------------------------- 换连接


def _merged(ctx: AdminContext, tool: InstalledToolTable, data: ToolConnectionIn) -> Connection:
    """新给的地址、认证代替旧的；只换一项时另一项解密旧值沿用。"""
    if data.server_url is not None and data.auth is not None:
        return connection_from_input(data.server_url, data.auth)
    current = stored_connection(tool, ctx.require_cipher())
    if data.auth is None:
        url = data.server_url.get_secret_value().strip() if data.server_url else current.url
        return Connection(url, current.auth_kind, current.header_names, current.secret)
    return connection_from_input(SecretStr(current.url), data.auth)


def _connection_summary(before: dict[str, Any], tool: InstalledToolTable) -> dict[str, Any]:
    """审计里只记变了的：源、脱敏后的地址、认证方式、请求头名、凭据提示的新旧值。"""
    after = _connection_facts(tool)
    return {
        key: {"old": before[key], "new": after[key]} for key in after if before[key] != after[key]
    }


def _connection_facts(tool: InstalledToolTable) -> dict[str, Any]:
    return {
        "server_origin": tool.server_origin,
        "server_url_hint": tool.server_url_hint,
        "auth_kind": tool.auth_kind,
        "auth_header_names": list(tool.auth_header_names),
        "secret_hint": tool.secret_hint,
    }


async def update_connection(
    ctx: AdminContext, tool_id: str, data: ToolConnectionIn, *, if_match: str | None
) -> ToolOut:
    tool = await _locked(ctx, tool_id)
    _ensure_mcp(tool)
    assert_if_match(if_match, tool_etag(tool))
    event = toolhub_event(ctx, CONNECTION_ACTION, tool_target(tool), {})
    async with audited(ctx, event):
        connection = _merged(ctx, tool, data)
        per_binding = tool.credential_mode == CredentialMode.PER_BINDING.value
        if per_binding and connection.auth_kind is AuthKind.NONE:
            raise credential_mode_mismatch(_NONE_PER_BINDING)
        discovery = await discover_or_fail(ctx, connection, exclude_id=tool.id)
    before = _connection_facts(tool)
    origin = discovery.target.origin
    store_connection(
        tool, encrypt_connection(connection, ctx.require_cipher(), tool.id, origin=origin)
    )
    _touch(tool)
    auth_changed = (before["auth_kind"], before["auth_header_names"]) != (
        tool.auth_kind,
        list(tool.auth_header_names),
    )
    cleared = (
        len(await clear_binding_credentials(ctx.session, tool.id))
        if per_binding and auth_changed
        else 0
    )
    rows, changes = await write_listing(
        ctx.session, tool, discovery.facts, discovery.listing, now=utcnow(), settings=ctx.settings
    )
    summary = {**_connection_summary(before, tool), "sync": changes.counts()}
    if cleared:
        summary["cleared_binding_credentials"] = cleared
    event = toolhub_event(ctx, CONNECTION_ACTION, tool_target(tool), summary)
    await record_change(ctx, event, topic=TOOL_CHANGED_TOPIC, payload=tool_changed_payload(tool))
    await _operations_changed(ctx, tool, rows, changes)
    return await tool_out(ctx, tool)


async def _operations_changed(
    ctx: AdminContext, tool: InstalledToolTable, rows: list[Any], changes: SyncChanges
) -> None:
    metrics = sync_metrics(_registry(ctx))
    if metrics is not None:
        metrics.record(tool.id, ok=True, changes=changes)
    if changes.any:
        await ctx.stores.enqueue_event(
            OPERATIONS_CHANGED_TOPIC, changed_payload(tool.id, rows, changes)
        )


# ---------------------------------------------------------------- 启停与删除


async def enable_tool(ctx: AdminContext, tool_id: str) -> ToolOut:
    """已启用的原样返回；已吊销的不能启用（409）。MCP 工具启用后尽快同步一次（下一轮定时同步）。"""
    tool = await _locked(ctx, tool_id)
    if tool.status == ToolStatus.ENABLED.value:
        return await tool_out(ctx, tool)
    async with audited(ctx, toolhub_event(ctx, ENABLE_ACTION, tool_target(tool), {})):
        if tool.status == ToolStatus.REVOKED.value:
            raise tool_revoked()
    tool.status = ToolStatus.ENABLED.value
    if tool.type == ToolType.MCP:
        tool.next_sync_at = utcnow()
    _touch(tool)
    summary = {"affected_agent_count": await _affected_agents(ctx, tool)}
    event = toolhub_event(ctx, ENABLE_ACTION, tool_target(tool), summary)
    await record_change(ctx, event, topic=TOOL_CHANGED_TOPIC, payload=tool_changed_payload(tool))
    return await tool_out(ctx, tool)


async def disable_tool(ctx: AdminContext, tool_id: str) -> ToolDisabledOut:
    """不查引用；已停用、已吊销的原样返回。线上用到它的运行报 TOOL_UNAVAILABLE（第 11 节）。"""
    tool = await _locked(ctx, tool_id)
    affected = await _affected_agents(ctx, tool)
    if tool.status == ToolStatus.ENABLED.value:
        tool.status = ToolStatus.DISABLED.value
        _touch(tool)
        event = toolhub_event(
            ctx, DISABLE_ACTION, tool_target(tool), {"affected_agent_count": affected}
        )
        payload = tool_changed_payload(tool)
        await record_change(ctx, event, topic=TOOL_CHANGED_TOPIC, payload=payload)
    out = await tool_out(ctx, tool)
    return ToolDisabledOut(**out.model_dump(), affected_agent_count=affected)


async def _package_archives(ctx: AdminContext, tool: InstalledToolTable) -> list[str]:
    """从仓库装的工具存着的制品，各个保留的版本都算；别的工具没有。"""
    if tool.source != ToolSource.STORE:
        return []
    return [row.object_key for row in await ctx.stores.packages.list_versions(tool.id)]


async def delete_tool_by_id(ctx: AdminContext, tool_id: str) -> None:
    tool = await _locked(ctx, tool_id)
    async with audited(ctx, toolhub_event(ctx, DELETE_ACTION, tool_target(tool), {})):
        bindings = await list_tool_bindings(ctx.session, tool.id)
        binding_ids = [row.id for row in bindings]
        references = await find_references(ctx, binding_ids=binding_ids) if bindings else []
        if references:
            raise tool_in_use(references)
    archives = await _package_archives(ctx, tool)
    package = {"package_id": tool.package_id, "version": tool.package_version} if archives else {}
    summary = {
        "name": tool.name,
        "server_origin": tool.server_origin,
        **package,
        "affected_agent_count": len({row.agent_id for row in bindings}),
        "deleted_bindings": await delete_tool(ctx.session, tool),
        "deleted_grants": await delete_tool_grants(ctx.session, tool.id),
    }
    payload = {**tool_changed_payload(tool), "deleted": True, "binding_ids": binding_ids}
    event = toolhub_event(ctx, DELETE_ACTION, tool_target(tool), summary)
    await record_change(ctx, event, topic=TOOL_CHANGED_TOPIC, payload=payload)
    if archives:
        await ctx.stores.commit()
        await discard_archives(ctx, str(tool.package_id), archives)


# ---------------------------------------------------------------- 手动同步


def _runner_deps(ctx: AdminContext) -> SyncRunnerDeps | None:
    db = getattr(ctx.request.app.state, "db", None)
    factory = getattr(db, "session_factory", None)
    if factory is None or ctx.cipher is None:
        return None
    return SyncRunnerDeps(ctx.settings, factory, ctx.cipher, _registry(ctx))


async def sync_tool(ctx: AdminContext, tool_id: str) -> ToolSyncOut:
    tool = await require_tool(ctx, tool_id)
    _ensure_mcp(tool)
    event = toolhub_event(ctx, SYNC_ACTION, tool_target(tool), {})
    async with audited(ctx, event):
        connection = stored_connection(tool, ctx.require_cipher())
        try:
            discovery = await discover_or_fail(ctx, connection, exclude_id=tool.id)
        except AppError as exc:
            deps = _runner_deps(ctx)
            if deps is not None:
                await record_sync_failure(deps, tool.id, exc.detail or exc.title)
            raise
    tool = await _locked(ctx, tool_id)
    rows, changes = await write_listing(
        ctx.session, tool, discovery.facts, discovery.listing, now=utcnow(), settings=ctx.settings
    )
    await ctx.audit.record(toolhub_event(ctx, SYNC_ACTION, tool_target(tool), changes.summary()))
    await _operations_changed(ctx, tool, rows, changes)
    return ToolSyncOut(
        added=list(changes.added), changed=list(changes.changed), removed=list(changes.removed)
    )
