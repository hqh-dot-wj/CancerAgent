"""智能体的工具绑定（docs/design/toolhub-v1.md 第 6、7、9.2 节「绑定」，agent-v1.md 第 8 节）。

- 新建：工具不存在 404 TOOL_NOT_FOUND；对工具没有 use 403 TOOL_NOT_USABLE（记拒绝审计）；
  之后依次查工具启用（409 TOOL_DISABLED）、凭据（400）、操作可调用（400），再在这个智能体的
  咨询锁里查数量上限（409）、别名（409），分函数名、加密凭据、插入；
- 修改：先校验再改（加的操作要可调用；去掉的操作被线上版本的工具节点用着时 409；凭据要合工具
  的写法），确实有变化时 version 加 1、记审计；config_override.credential 显式传 null 是清空；
- 删除：当前线上版本还引用它时 409 TOOL_BINDING_IN_USE，绑定的操作随外键级联删除；
- per_binding 的函数工具不带 credential，改带 config、secrets（binding_function_config.py）。

审计记在智能体上（toolhub.binding.create、.update、.delete），summary 带绑定 ID、工具、别名、
操作的增减、确认开关和凭据的脱敏提示；outbox 是 toolhub.binding.changed。
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from app.core.etag import assert_if_match
from app.core.utils import new_prefixed_id, utcnow
from app.iam.deps import record_denial
from app.iam.permissions import ResourceType
from app.iam.resource_deps import AuthorizedResource, batch_allowed_actions
from app.iam.resources import ResourceRef
from app.toolhub.admin.binding_function_config import (
    apply_binding_config,
    binding_config_plan,
    binding_config_schema,
    binding_config_schemas,
)
from app.toolhub.admin.binding_rules import (
    BindingSecret,
    BindingView,
    binding_etag,
    binding_out,
    binding_secret,
    not_callable,
    ordered_operations,
)
from app.toolhub.admin.context import (
    AdminContext,
    agent_target,
    agent_uuid,
    create_once,
    find_references,
    record_change,
    rejections_audited,
    toolhub_event,
    touch,
)
from app.toolhub.admin.function_names import (
    alias_from_tool_name,
    assign_function_names,
    unique_alias,
)
from app.toolhub.enums import CredentialMode, ToolStatus, ToolType
from app.toolhub.errors import (
    binding_alias_duplicate,
    credential_mode_mismatch,
    tool_binding_in_use,
    tool_binding_limit,
    tool_binding_not_found,
    tool_disabled,
    tool_not_found,
    tool_not_usable,
    tool_operation_not_callable,
)
from app.toolhub.schemas.bindings import (
    BindingConfigOverrideIn,
    ToolBindingCreateIn,
    ToolBindingOut,
    ToolBindingUpdateIn,
)
from app.toolhub.tables import (
    BINDING_ID_PREFIX,
    BINDINGS_PER_AGENT_MAX,
    InstalledToolTable,
    ToolBindingOperationTable,
    ToolBindingTable,
    ToolOperationTable,
)

__all__ = [
    "BINDING_CHANGED_TOPIC",
    "create_binding",
    "delete_binding",
    "list_agent_bindings",
    "update_binding",
]

BINDING_CHANGED_TOPIC = "toolhub.binding.changed"
CREATE_ACTION = "toolhub.binding.create"
UPDATE_ACTION = "toolhub.binding.update"
DELETE_ACTION = "toolhub.binding.delete"
USE_ACTION = "use"
TOOL_NOT_USABLE_CODE = "TOOL_NOT_USABLE"
CREDENTIAL_FIELD = "credential"
RATE_LIMIT_FIELD = "rate_limit_per_minute"

type Changes = dict[str, dict[str, Any]]


@dataclass(frozen=True, slots=True)
class _OperationsPlan:
    added: list[str]
    removed: list[str]


@dataclass(frozen=True, slots=True)
class _CredentialUpdate:
    """要写进绑定的密文和提示；都为 None 表示清空。"""

    secret_enc: str | None
    hint: str | None


def _changed_payload(row: ToolBindingTable, *, deleted: bool) -> dict[str, Any]:
    return {"binding_id": row.id, "agent_id": str(row.agent_id), "deleted": deleted}


def _links(
    binding: ToolBindingTable, names: dict[str, str], now: datetime
) -> list[ToolBindingOperationTable]:
    return [
        ToolBindingOperationTable(
            binding_id=binding.id,
            operation=operation,
            agent_id=binding.agent_id,
            function_name=function_name,
            created_at=now,
        )
        for operation, function_name in names.items()
    ]


async def _operations_by_name(ctx: AdminContext, tool_id: str) -> dict[str, ToolOperationTable]:
    rows = await ctx.stores.operations.list_operations([tool_id])
    return {row.name: row for row in rows}


# ---------------------------------------------------------------- 列表


async def list_agent_bindings(ctx: AdminContext, agent: AuthorizedResource) -> list[ToolBindingOut]:
    """按创建时间排；每个绑定带启用的操作和函数名。各类行一类一条查询，不逐个绑定查库。"""
    rows = await ctx.stores.bindings.list_bindings(agent_uuid(agent))
    if not rows:
        return []
    tool_ids = {row.tool_id for row in rows}
    tools = await ctx.stores.operations.get_tools(tool_ids)
    schemas = await binding_config_schemas(ctx, list(tools.values()))
    operations = await ctx.stores.operations.list_operations(tool_ids)
    links = await ctx.stores.bindings.list_binding_operations([row.id for row in rows])
    by_tool: defaultdict[str, dict[str, ToolOperationTable]] = defaultdict(dict)
    for operation in operations:
        by_tool[operation.tool_id][operation.name] = operation
    by_binding: defaultdict[str, list[ToolBindingOperationTable]] = defaultdict(list)
    for link in links:
        by_binding[link.binding_id].append(link)
    views = (
        BindingView(row, tools[row.tool_id], by_tool[row.tool_id], by_binding[row.id])
        for row in rows
        if row.tool_id in tools
    )
    return [binding_out(replace(view, config_schema=schemas.get(view.tool.id))) for view in views]


# ---------------------------------------------------------------- 新建


async def _usable_tool(
    ctx: AdminContext, agent: AuthorizedResource, tool_id: str
) -> InstalledToolTable:
    """请求体里的工具：不存在 404；对它没有 use 时记拒绝审计、403 TOOL_NOT_USABLE。"""
    tool = await ctx.stores.operations.get_tool(tool_id)
    if tool is None:
        raise tool_not_found()
    ref = ResourceRef(ResourceType.TOOL, tool.id, None, tool.name)
    actions = await batch_allowed_actions(ctx.principal, ctx.iam, [ref])
    if USE_ACTION in actions.get(tool.id, frozenset()):
        return tool
    await record_denial(
        ctx.request,
        ctx.audit,
        ctx.principal,
        error_code=TOOL_NOT_USABLE_CODE,
        summary={"action": USE_ACTION, "agent_id": agent.ref.resource_id},
        resource_type=ResourceType.TOOL.value,
        resource_id=tool.id,
        resource_name=tool.name,
    )
    raise tool_not_usable()


def _create_secret(tool: InstalledToolTable, data: ToolBindingCreateIn) -> BindingSecret | None:
    credential = data.config_override.credential
    if credential is None:
        per_binding = tool.credential_mode == CredentialMode.PER_BINDING
        if per_binding and tool.type == ToolType.MCP:
            raise credential_mode_mismatch("工具要求每个绑定自带凭据")
        return None
    return binding_secret(tool, credential)


async def _reserve_alias(
    ctx: AdminContext, agent_id: uuid.UUID, tool: InstalledToolTable, alias: str | None
) -> str:
    """在智能体的咨询锁里调：不填时按工具名生成（7.2），填了的重复时 409。"""
    taken = await ctx.stores.bindings.list_aliases(agent_id)
    if alias is None:
        return unique_alias(alias_from_tool_name(tool.name), taken)
    if alias in taken:
        raise binding_alias_duplicate()
    return alias


def _new_binding(
    ctx: AdminContext,
    agent_id: uuid.UUID,
    *,
    tool: InstalledToolTable,
    alias: str,
    data: ToolBindingCreateIn,
    secret: BindingSecret | None,
) -> ToolBindingTable:
    """ID 先生成：凭据的 AAD 和函数名冲突的后缀都要用它。"""
    binding_id = new_prefixed_id(BINDING_ID_PREFIX)
    now = utcnow()
    return ToolBindingTable(
        id=binding_id,
        agent_id=agent_id,
        tool_id=tool.id,
        alias=alias,
        require_confirmation=data.require_confirmation,
        secret_enc=secret.encrypt(ctx.require_cipher(), binding_id) if secret else None,
        secret_hint=secret.hint if secret else None,
        secret_hints={},
        config_override={},
        rate_limit_per_minute=data.rate_limit_per_minute,
        created_by=ctx.principal.user_id,
        version=1,
        created_at=now,
        updated_at=now,
    )


async def _insert_binding(
    ctx: AdminContext, agent_id: uuid.UUID, tool: InstalledToolTable, data: ToolBindingCreateIn
) -> BindingView:
    if tool.status != ToolStatus.ENABLED:
        raise tool_disabled()
    secret = _create_secret(tool, data)
    operations = await _operations_by_name(ctx, tool.id)
    bad = not_callable(data.enabled_operations, operations)
    if bad:
        raise tool_operation_not_callable(bad)
    schema = await binding_config_schema(ctx, tool)
    plan = binding_config_plan(tool, schema, data.config_override)
    bindings = ctx.stores.bindings
    await bindings.lock_agent_bindings(agent_id)
    if await bindings.count_bindings(agent_id) >= BINDINGS_PER_AGENT_MAX:
        raise tool_binding_limit(BINDINGS_PER_AGENT_MAX)
    alias = await _reserve_alias(ctx, agent_id, tool, data.alias)
    row = _new_binding(ctx, agent_id, tool=tool, alias=alias, data=data, secret=secret)
    apply_binding_config(ctx.require_cipher, row, plan)
    order = ordered_operations(data.enabled_operations, operations)
    taken = await bindings.list_function_names(agent_id)
    links = _links(row, assign_function_names(alias, row.id, order, taken), row.created_at)
    await bindings.add_binding(row, links)
    return BindingView(row, tool, operations, links, schema)


async def _create(
    ctx: AdminContext, agent: AuthorizedResource, data: ToolBindingCreateIn
) -> ToolBindingOut:
    tool = await _usable_tool(ctx, agent, data.tool_id)
    attempt = {
        "tool_id": tool.id,
        "tool_name": tool.name,
        "alias": data.alias,
        "operations": list(data.enabled_operations),
    }
    async with rejections_audited(
        ctx, toolhub_event(ctx, CREATE_ACTION, agent_target(agent), attempt)
    ):
        view = await _insert_binding(ctx, agent_uuid(agent), tool, data)
    row = view.binding
    summary = {
        **attempt,
        "binding_id": row.id,
        "alias": row.alias,
        "function_names": sorted(link.function_name for link in view.links),
        "require_confirmation": row.require_confirmation,
        "credential_hint": row.secret_hint,
        "config_items": sorted(row.config_override),
        "secret_items": sorted(row.secret_hints),
        "rate_limit_per_minute": row.rate_limit_per_minute,
    }
    event = toolhub_event(ctx, CREATE_ACTION, agent_target(agent), summary)
    await record_change(
        ctx, event, topic=BINDING_CHANGED_TOPIC, payload=_changed_payload(row, deleted=False)
    )
    return binding_out(view)


async def create_binding(
    ctx: AdminContext,
    agent: AuthorizedResource,
    data: ToolBindingCreateIn,
    idempotency_key: str | None,
) -> ToolBindingOut:
    """带 Idempotency-Key 时同一个人、同一个智能体、同样的请求体只建一次。"""
    return await create_once(
        ctx,
        scope=f"{CREATE_ACTION}:{agent.ref.resource_id}",
        key=idempotency_key,
        payload=data,
        create=lambda: _create(ctx, agent, data),
        model=ToolBindingOut,
    )


# ---------------------------------------------------------------- 修改


async def _locked_view(
    ctx: AdminContext, agent: AuthorizedResource, binding_id: str
) -> BindingView:
    """绑定不属于这个智能体时和不存在一样，404。"""
    row = await ctx.stores.bindings.lock_binding(agent_uuid(agent), binding_id)
    tool = await ctx.stores.operations.get_tool(row.tool_id) if row is not None else None
    if row is None or tool is None:
        raise tool_binding_not_found()
    operations = await _operations_by_name(ctx, tool.id)
    links = await ctx.stores.bindings.list_binding_operations([row.id])
    return BindingView(row, tool, operations, links, await binding_config_schema(ctx, tool))


async def _check_removable(
    ctx: AdminContext, binding: ToolBindingTable, removed: list[str]
) -> None:
    """线上版本的工具节点还在用的操作不能去掉；只被智能体节点整体使用的照样允许（7.1）。"""
    references = await find_references(ctx, binding_ids=[binding.id])
    gone = set(removed)
    blocking = [
        ref
        for ref in references
        if ref.operations is not None and gone.intersection(ref.operations)
    ]
    if blocking:
        raise tool_binding_in_use(blocking)


async def _operations_plan(
    ctx: AdminContext, view: BindingView, wanted: list[str] | None
) -> _OperationsPlan:
    if wanted is None:
        return _OperationsPlan(added=[], removed=[])
    current = {link.operation for link in view.links}
    added = ordered_operations([name for name in wanted if name not in current], view.operations)
    removed = sorted(current.difference(wanted))
    if added and view.tool.status != ToolStatus.ENABLED:
        raise tool_disabled()
    bad = not_callable(added, view.operations)
    if bad:
        raise tool_operation_not_callable(bad)
    if removed:
        await _check_removable(ctx, view.binding, removed)
    return _OperationsPlan(added=added, removed=removed)


def _credential_update(
    ctx: AdminContext, view: BindingView, override: BindingConfigOverrideIn | None
) -> _CredentialUpdate | None:
    """None 表示不改凭据；credential 显式传 null 是清空，传了值是更换（不能读取）。"""
    if override is None or CREDENTIAL_FIELD not in override.model_fields_set:
        return None
    if override.credential is None:  # 函数工具的 secret_enc 是密钥配置，credential: null 不动它
        mcp = view.tool.type == ToolType.MCP
        return _CredentialUpdate(secret_enc=None, hint=None) if mcp else None
    secret = binding_secret(view.tool, override.credential)
    cipher = ctx.require_cipher()
    return _CredentialUpdate(secret_enc=secret.encrypt(cipher, view.binding.id), hint=secret.hint)


async def _apply_operations(
    ctx: AdminContext, view: BindingView, plan: _OperationsPlan
) -> list[ToolBindingOperationTable]:
    """先删后加。taken 在删之前取：这次去掉的函数名不在同一次修改里给别的操作用。"""
    binding = view.binding
    bindings = ctx.stores.bindings
    taken = await bindings.list_function_names(binding.agent_id)
    await bindings.remove_operations(binding.id, plan.removed)
    names = assign_function_names(binding.alias, binding.id, plan.added, taken)
    added = _links(binding, names, utcnow())
    if added:
        await bindings.add_operations(added)
    gone = set(plan.removed)
    return [link for link in view.links if link.operation not in gone] + added


def _apply_settings(binding: ToolBindingTable, data: ToolBindingUpdateIn) -> Changes:
    changes: Changes = {}
    confirm = data.require_confirmation
    if confirm is not None and confirm != binding.require_confirmation:
        changes["require_confirmation"] = {"old": binding.require_confirmation, "new": confirm}
        binding.require_confirmation = confirm
    limit = data.rate_limit_per_minute
    if RATE_LIMIT_FIELD in data.model_fields_set and limit != binding.rate_limit_per_minute:
        changes[RATE_LIMIT_FIELD] = {"old": binding.rate_limit_per_minute, "new": limit}
        binding.rate_limit_per_minute = limit
    return changes


def _apply_credential(binding: ToolBindingTable, update: _CredentialUpdate | None) -> Changes:
    if update is None or (update.secret_enc is None and binding.secret_enc is None):
        return {}
    change = {"old_hint": binding.secret_hint, "new_hint": update.hint}
    binding.secret_enc = update.secret_enc
    binding.secret_hint = update.hint
    return {CREDENTIAL_FIELD: change}


async def _apply_update(
    ctx: AdminContext, view: BindingView, data: ToolBindingUpdateIn
) -> tuple[Changes, BindingView]:
    """全部校验通过以后才动数据。"""
    plan = await _operations_plan(ctx, view, data.enabled_operations)
    credential = _credential_update(ctx, view, data.config_override)
    config_plan = binding_config_plan(view.tool, view.config_schema, data.config_override)
    changes: Changes = {}
    links = list(view.links)
    if plan.added or plan.removed:
        links = await _apply_operations(ctx, view, plan)
        changes["operations"] = {"added": plan.added, "removed": plan.removed}
    changes |= _apply_settings(view.binding, data)
    changes |= _apply_credential(view.binding, credential)
    changes |= apply_binding_config(ctx.require_cipher, view.binding, config_plan)
    return changes, replace(view, links=links)


async def update_binding(
    ctx: AdminContext,
    agent: AuthorizedResource,
    binding_id: str,
    data: ToolBindingUpdateIn,
    *,
    if_match: str | None,
) -> ToolBindingOut:
    """alias、tool_id 不能改；没有任何变化时不加 version、不记审计。"""
    await ctx.stores.bindings.lock_agent_bindings(agent_uuid(agent))
    view = await _locked_view(ctx, agent, binding_id)
    row = view.binding
    assert_if_match(if_match, binding_etag(row))
    target = agent_target(agent)
    base = {"binding_id": row.id, "tool_id": row.tool_id, "alias": row.alias}
    async with rejections_audited(ctx, toolhub_event(ctx, UPDATE_ACTION, target, base)):
        changes, view = await _apply_update(ctx, view, data)
    if not changes:
        return binding_out(view)
    touch(row)
    await ctx.stores.flush()
    event = toolhub_event(ctx, UPDATE_ACTION, target, {**base, "changes": changes})
    await record_change(
        ctx, event, topic=BINDING_CHANGED_TOPIC, payload=_changed_payload(row, deleted=False)
    )
    return binding_out(view)


# ---------------------------------------------------------------- 删除


async def delete_binding(ctx: AdminContext, agent: AuthorizedResource, binding_id: str) -> None:
    """当前线上版本还引用它时 409；只有草稿引用的照删，草稿校验会报 TOOL_BINDING_NOT_FOUND。"""
    view = await _locked_view(ctx, agent, binding_id)
    row = view.binding
    summary = {
        "binding_id": row.id,
        "tool_id": row.tool_id,
        "tool_name": view.tool.name,
        "alias": row.alias,
        "operations": sorted(link.operation for link in view.links),
    }
    event = toolhub_event(ctx, DELETE_ACTION, agent_target(agent), summary)
    async with rejections_audited(ctx, event):
        references = await find_references(ctx, binding_ids=[row.id])
        if references:
            raise tool_binding_in_use(references)
    await ctx.stores.bindings.delete_binding(row)
    await record_change(
        ctx, event, topic=BINDING_CHANGED_TOPIC, payload=_changed_payload(row, deleted=True)
    )
