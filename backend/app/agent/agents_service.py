"""智能体的增删改查（docs/design/agent-v1.md 第 12.1、12.6、12.7、19 节）。

也放草稿、版本服务共用的部分：请求上下文、审计事件、接口模型的组装。

- 守卫挂在路由上（require_resource / require_permission），走到这里时登录人已有所需动作；
- 写之前锁住智能体行（repo.lock_agent）。守卫之后才被删除的（并发）报 404 AGENT_NOT_FOUND；
- 成功的写操作和业务在同一事务里记审计；被拒绝的用 reject() 记失败审计（独立事务）。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import repo
from app.agent.dsl import default_graph, graph_hash
from app.agent.enums import AgentKind, AgentStatus
from app.agent.errors import agent_not_found
from app.agent.repo import AgentFilters, agent_cursor
from app.agent.schemas import (
    AgentCreateIn,
    AgentListItem,
    AgentOut,
    AgentUpdateIn,
    AgentVersionBrief,
)
from app.agent.tables import AgentTable, AgentVersionTable
from app.core.audit import ActorType, AuditActor, AuditEvent, AuditSink, record_rejection
from app.core.config import Settings
from app.core.errors import AppError
from app.core.idempotency import IdempotencyStore
from app.core.pagination import CursorPage
from app.core.utils import utcnow, uuid7
from app.iam.authz import allowed_actions
from app.iam.deps import AuditSinkDep, DbSessionDep, IamStoreDep, PrincipalDep, app_settings
from app.iam.permissions import ResourceType
from app.iam.ports import IamStore
from app.iam.principal import Principal
from app.iam.resource_deps import AuthorizedResource, batch_allowed_actions
from app.iam.resources import BoundResources, BoundResourcesDep, ResourceRef
from app.iam.schemas.common import UserBrief
from app.iam.subjects import user_brief
from app.iam.visibility import visible_scope
from app.toolhub.service import ToolhubService, installed_toolhub_service

__all__ = [
    "AGENT_CATEGORY",
    "AGENT_RESOURCE",
    "AgentContext",
    "AgentContextDep",
    "agent_context",
    "agent_event",
    "agent_id_of",
    "agent_out",
    "agent_ref",
    "create_agent",
    "current_version_of",
    "delete_agent",
    "get_agent",
    "has_unpublished_changes",
    "list_agents",
    "load_agent_out",
    "lock_for_write",
    "principal_brief",
    "record_agent_event",
    "reject",
    "update_agent",
    "user_briefs",
]

AGENT_CATEGORY = "agent"
AGENT_RESOURCE = ResourceType.AGENT
CREATE_SCOPE = "agent.create"

SettingsDep = Annotated[Settings, Depends(app_settings)]


# ---------------------------------------------------------------- 请求上下文与审计


@dataclass(frozen=True, slots=True)
class AgentContext:
    """一次智能体请求：操作人、请求事务、审计、配置、IAM 存储与资源解析器，共用一个数据库会话。

    toolhub 是 app.state 上的那一份（发布校验查工具绑定和 HTTP 目标），没装配时为 None：
    图里用不到工具就不需要它。
    """

    principal: Principal
    session: AsyncSession
    audit: AuditSink
    settings: Settings
    store: IamStore
    resources: BoundResources
    toolhub: ToolhubService | None = None


async def agent_context(
    *,
    request: Request,
    principal: PrincipalDep,
    session: DbSessionDep,
    audit: AuditSinkDep,
    store: IamStoreDep,
    resources: BoundResourcesDep,
    settings: SettingsDep,
) -> AgentContext:
    """只做装配：动作由路由上的守卫先校验（同一请求内 principal 有缓存）。"""
    return AgentContext(
        principal=principal,
        session=session,
        audit=audit,
        settings=settings,
        store=store,
        resources=resources,
        toolhub=installed_toolhub_service(request.app.state),
    )


AgentContextDep = Annotated[AgentContext, Depends(agent_context)]


def agent_ref(row: AgentTable) -> ResourceRef:
    return ResourceRef(AGENT_RESOURCE, str(row.id), owner_id=row.owner_id, name=row.name)


def agent_event(
    ctx: AgentContext, action: str, ref: ResourceRef, summary: Mapping[str, Any]
) -> AuditEvent:
    principal = ctx.principal
    actor = AuditActor(
        actor_id=principal.user_id,
        actor_type=ActorType.USER,
        actor_name=principal.display_name,
        ip=principal.client_ip,
        user_agent=principal.user_agent,
    )
    return AuditEvent(
        action=action,
        category=AGENT_CATEGORY,
        resource_type=AGENT_RESOURCE.value,
        resource_id=ref.resource_id,
        resource_name=ref.name,
        summary=dict(summary),
        actor=actor,
    )


async def record_agent_event(
    ctx: AgentContext, action: str, ref: ResourceRef, summary: Mapping[str, Any]
) -> None:
    """成功的写操作：和业务写在同一个事务里，回滚时一起回滚。"""
    await ctx.audit.record(agent_event(ctx, action, ref, summary))


async def reject(ctx: AgentContext, error: AppError, event: AuditEvent) -> AppError:
    """被拒绝的写操作记一条失败审计（独立事务，请求回滚也不丢），返回 error 交给调用方抛出。"""
    await record_rejection(ctx.audit, event, error_code=error.code)
    return error


def agent_id_of(resource: AuthorizedResource) -> uuid.UUID:
    """守卫找到的资源 id：解析器只认合法 UUID，这里不会失败。"""
    return uuid.UUID(resource.ref.resource_id)


async def lock_for_write(ctx: AgentContext, resource: AuthorizedResource) -> AgentTable:
    row = await repo.lock_agent(ctx.session, agent_id_of(resource))
    if row is None:
        raise agent_not_found()
    return row


# ---------------------------------------------------------------- 接口模型


def principal_brief(principal: Principal) -> UserBrief:
    return UserBrief(
        id=principal.user_id, username=principal.username, display_name=principal.display_name
    )


async def user_briefs(store: IamStore, user_ids: Collection[str]) -> dict[str, UserBrief]:
    """最后编辑人、发布人；账号已删除的不返回，接口里为 null。"""
    ids = sorted({user_id for user_id in user_ids if user_id})
    if not ids:
        return {}
    users = await store.list_users_by_ids(ids)
    return {user.id: user_brief(user) for user in users}


def _version_brief(version: AgentVersionTable | None) -> AgentVersionBrief | None:
    if version is None:
        return None
    return AgentVersionBrief(
        id=str(version.id), version=version.version, published_at=version.published_at
    )


def has_unpublished_changes(row: AgentTable, current: AgentVersionTable | None) -> bool:
    """没发布过时草稿整个都还没发布，为真；前端没发布过时只显示「未发布」。"""
    return current is None or current.graph_hash != row.draft_hash


def _item_fields(
    row: AgentTable, current: AgentVersionTable | None, actions: Collection[str]
) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "name": row.name,
        "description": row.description,
        "kind": AgentKind(row.kind),
        "owner_id": row.owner_id,
        "current_version": _version_brief(current),
        "has_unpublished_changes": has_unpublished_changes(row, current),
        "updated_at": row.updated_at,
        "my_actions": sorted(actions),
    }


def agent_out(
    row: AgentTable,
    current: AgentVersionTable | None,
    actions: Collection[str],
    editor: UserBrief | None,
) -> AgentOut:
    return AgentOut(
        **_item_fields(row, current, actions),
        draft_revision=row.draft_revision,
        draft_updated_at=row.draft_updated_at,
        draft_updated_by=editor,
        created_at=row.created_at,
    )


async def current_version_of(ctx: AgentContext, row: AgentTable) -> AgentVersionTable | None:
    if row.current_version_id is None:
        return None
    versions = await repo.get_versions(ctx.session, [row.current_version_id])
    return versions.get(row.current_version_id)


async def load_agent_out(ctx: AgentContext, row: AgentTable, actions: Collection[str]) -> AgentOut:
    current = await current_version_of(ctx, row)
    editors = await user_briefs(ctx.store, [row.draft_updated_by])
    return agent_out(row, current, actions, editors.get(row.draft_updated_by))


# ---------------------------------------------------------------- 接口


async def list_agents(
    ctx: AgentContext,
    filters: AgentFilters,
    *,
    action: str | None,
    cursor: str | None,
    limit: int,
) -> CursorPage[AgentListItem]:
    """管理列表口径：所有者、有任一级授权，或持有 manage_any / read_any；action=use 只列能用的。"""
    scope = visible_scope(ctx.principal, AGENT_RESOURCE, action=action)
    page = await repo.list_agents(ctx.session, scope, filters, cursor=cursor, limit=limit)
    current_ids = [row.current_version_id for row in page.rows if row.current_version_id]
    versions = await repo.get_versions(ctx.session, current_ids)
    refs = [agent_ref(row) for row in page.rows]
    actions = await batch_allowed_actions(ctx.principal, ctx.store, refs)
    items = [
        AgentListItem(
            **_item_fields(
                row,
                versions.get(row.current_version_id) if row.current_version_id else None,
                actions[str(row.id)],
            )
        )
        for row in page.rows
    ]
    return page.to_page(items, agent_cursor)


async def _create(ctx: AgentContext, data: AgentCreateIn) -> AgentOut:
    """新建人是所有者；草稿是这种类型的默认草稿（第 2.9 节），revision 从 1 开始。"""
    principal = ctx.principal
    graph = default_graph(data.kind)
    row = AgentTable(
        id=uuid7(),
        name=data.name,
        description=data.description,
        kind=data.kind.value,
        owner_id=principal.user_id,
        status=AgentStatus.ACTIVE.value,
        draft=graph.model_dump(mode="json"),
        draft_revision=1,
        draft_hash=graph_hash(graph),
        draft_updated_by=principal.user_id,
        draft_updated_at=utcnow(),
    )
    await repo.add_agent(ctx.session, row)
    ref = agent_ref(row)
    await record_agent_event(ctx, "agent.create", ref, {"name": row.name, "kind": row.kind})
    actions = allowed_actions(principal, ref, None)
    return agent_out(row, None, actions, principal_brief(principal))


async def create_agent(
    ctx: AgentContext,
    data: AgentCreateIn,
    *,
    idempotency: IdempotencyStore | None,
    idempotency_key: str | None,
) -> AgentOut:
    """带 Idempotency-Key 时同一个人、同样的请求体只建一次，重复请求回放第一次的结果。

    先提交事务、再把结果记成已完成：提交失败时占位被清掉，不会回放出一个没落库的智能体。
    """
    if idempotency is None or not idempotency_key:
        return await _create(ctx, data)

    async def handler() -> dict[str, Any]:
        out = await _create(ctx, data)
        await ctx.session.commit()
        return out.model_dump(mode="json")

    outcome = await idempotency.execute(
        scope=f"{CREATE_SCOPE}:{ctx.principal.user_id}",
        idempotency_key=idempotency_key,
        request_payload=data.model_dump(mode="json"),
        handler=handler,
    )
    return AgentOut.model_validate(outcome.value)


async def get_agent(ctx: AgentContext, resource: AuthorizedResource) -> AgentOut:
    row = await repo.get_agent(ctx.session, agent_id_of(resource))
    if row is None:
        raise agent_not_found()
    return await load_agent_out(ctx, row, resource.actions)


async def update_agent(
    ctx: AgentContext, resource: AuthorizedResource, data: AgentUpdateIn
) -> AgentOut:
    """只改名称和说明；值没变时不写库、不记审计。"""
    row = await lock_for_write(ctx, resource)
    wanted = {"name": data.name, "description": data.description}
    changed = {
        name: value
        for name, value in wanted.items()
        if value is not None and getattr(row, name) != value
    }
    if changed:
        for name, value in changed.items():
            setattr(row, name, value)
        await ctx.session.flush()
        summary = {"name": row.name, "kind": row.kind, "fields": sorted(changed)}
        await record_agent_event(ctx, "agent.update", agent_ref(row), summary)
    return await load_agent_out(ctx, row, resource.actions)


async def delete_agent(ctx: AgentContext, resource: AuthorizedResource) -> None:
    """软删除：之后解析器当作不存在。授权行一起删掉，版本和运行留给清理任务。"""
    row = await lock_for_write(ctx, resource)
    row.status = AgentStatus.DELETED.value
    await ctx.session.flush()
    await ctx.store.delete_resource_grants(AGENT_RESOURCE, str(row.id))
    summary = {"name": row.name, "kind": row.kind}
    await record_agent_event(ctx, "agent.delete", agent_ref(row), summary)
