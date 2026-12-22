"""换向量模型接口（K4，docs/design/knowledge-v1.md 第 11.5 节）：发起、列表、详情、切换、回滚、
退役、取消、重试。

路径相对 /api/admin/v1/knowledge-bases。守卫 require_resource 从路径取 kb_id：库不存在、删除中或对他
一个动作也没有 → 404，缺 view / edit → 403。迁移 id 只在这个库下面找，别的库的迁移一律 404。
守卫排在其他依赖前面：被拒的请求不会再去打开别的依赖、校验请求体。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import JSONResponse

from app.core.errors import ProblemDetail, problem_response
from app.core.pagination import CursorPage
from app.iam.deps import AuditSinkDep, DbSessionDep, PrincipalDep
from app.iam.permissions import ResourceType
from app.iam.resource_deps import AuthorizedResource, require_resource
from app.knowledge.deps import KnowledgeSettingsDep, ModelHubPortDep, TaskQueueDep
from app.knowledge.model_access import ModelAccessDep
from app.knowledge.schemas.spaces import MigrationOut, MigrationStartIn, MigrationSwitchIn
from app.knowledge.spaces import service
from app.knowledge.spaces.progress import backfill_cost
from app.knowledge.spaces.service import KbTarget, SpaceRequest

router = APIRouter()

MIGRATIONS_PATH = "/{kb_id}/space-migrations"
MIGRATION_PATH = MIGRATIONS_PATH + "/{migration_id}"
DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100

view_guard = require_resource(ResourceType.KNOWLEDGE_BASE, "kb_id", "view")
edit_guard = require_resource(ResourceType.KNOWLEDGE_BASE, "kb_id", "edit")

ViewableDep = Annotated[AuthorizedResource, Depends(view_guard)]
EditableDep = Annotated[AuthorizedResource, Depends(edit_guard)]

_CONFLICT: dict[int | str, dict[str, Any]] = {
    HTTPStatus.CONFLICT: {"model": ProblemDetail, "description": "当前状态不允许这个操作"}
}


async def space_request(
    *,
    session: DbSessionDep,
    audit: AuditSinkDep,
    queue: TaskQueueDep,
    settings: KnowledgeSettingsDep,
    principal: PrincipalDep,
) -> SpaceRequest:
    """和守卫共用同一请求内缓存的会话、审计与登录人。"""
    return SpaceRequest(
        session=session,
        audit=audit,
        queue=queue,
        settings=settings,
        actor_id=principal.user_id,
    )


SpaceRequestDep = Annotated[SpaceRequest, Depends(space_request)]


def _target(resource: AuthorizedResource) -> KbTarget:
    """守卫已经按 uuid 找到了这个库，资源 id 一定合法。"""
    return KbTarget(id=uuid.UUID(resource.ref.resource_id), name=resource.ref.name or "")


@router.get(MIGRATIONS_PATH, response_model=CursorPage[MigrationOut])
async def list_space_migrations(
    kb_id: str,
    *,
    resource: ViewableDep,
    session: DbSessionDep,
    model_hub: ModelHubPortDep,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> CursorPage[MigrationOut]:
    """这个库的换模型任务，按发起时间倒序；花费只给未结束的那一条，其余看详情。"""
    target = _target(resource)
    return await service.list_migrations(
        session, target.id, cursor=cursor, limit=limit, usage=model_hub.usage
    )


@router.post(
    MIGRATIONS_PATH,
    status_code=HTTPStatus.ACCEPTED,
    response_model=MigrationOut,
    responses=_CONFLICT,
)
async def start_space_migration(
    kb_id: str,
    body: MigrationStartIn,
    *,
    resource: EditableDep,
    ctx: SpaceRequestDep,
    model_hub: ModelHubPortDep,
    access: ModelAccessDep,
) -> MigrationOut:
    """发起换模型：新旧两个空间都写，后台回填旧分块的向量。

    目标空间的模型要有「使用」，否则 403 PERMISSION_DENIED，什么都不写。
    """
    await access.ensure_space_usable(model_hub, body.target_space_id)
    migration = await service.start_migration(ctx, _target(resource), model_hub, body)
    return MigrationOut.from_row(migration)


@router.get(MIGRATION_PATH, response_model=MigrationOut)
async def get_space_migration(
    kb_id: str,
    migration_id: str,
    *,
    resource: ViewableDep,
    session: DbSessionDep,
    model_hub: ModelHubPortDep,
) -> MigrationOut:
    """带速率、预计剩余（回填中）和这次回填的花费。"""
    migration = await service.get_migration(session, _target(resource).id, migration_id)
    now = datetime.now(UTC)
    cost = await backfill_cost(model_hub.usage, migration, now)
    return MigrationOut.from_row(migration, now=now, cost_cny=cost)


@router.post(MIGRATION_PATH + "/switch", response_model=MigrationOut, responses=_CONFLICT)
async def switch_space_migration(
    kb_id: str,
    migration_id: str,
    *,
    resource: EditableDep,
    request: Request,
    ctx: SpaceRequestDep,
    body: Annotated[MigrationSwitchIn | None, Body()] = None,
) -> MigrationOut | JSONResponse:
    """切到新空间。新空间还缺向量时退回回填并返回 409，状态变化照常保存。"""
    force_reason = body.force_reason if body is not None else None
    result = await service.switch_migration(ctx, _target(resource), migration_id, force_reason)
    if result.rejection is not None:
        return problem_response(request, result.rejection)
    return MigrationOut.from_row(result.migration)


@router.post(MIGRATION_PATH + "/rollback", response_model=MigrationOut, responses=_CONFLICT)
async def rollback_space_migration(
    kb_id: str, migration_id: str, *, resource: EditableDep, ctx: SpaceRequestDep
) -> MigrationOut:
    """切回旧空间；新空间进入保留期，重新计时。"""
    migration = await service.rollback_migration(ctx, _target(resource), migration_id)
    return MigrationOut.from_row(migration)


@router.post(MIGRATION_PATH + "/retire", response_model=MigrationOut, responses=_CONFLICT)
async def retire_space_migration(
    kb_id: str, migration_id: str, *, resource: EditableDep, ctx: SpaceRequestDep
) -> MigrationOut:
    """提前退役保留期空间：退役后不能再回滚，它的向量随后清理。"""
    migration = await service.retire_migration(ctx, _target(resource), migration_id)
    return MigrationOut.from_row(migration)


@router.post(MIGRATION_PATH + "/cancel", response_model=MigrationOut, responses=_CONFLICT)
async def cancel_space_migration(
    kb_id: str, migration_id: str, *, resource: EditableDep, ctx: SpaceRequestDep
) -> MigrationOut:
    """取消换模型：目标空间不再写入，已写的向量随后清理。"""
    migration = await service.cancel_migration(ctx, _target(resource), migration_id)
    return MigrationOut.from_row(migration)


@router.post(MIGRATION_PATH + "/retry", response_model=MigrationOut, responses=_CONFLICT)
async def retry_space_migration(
    kb_id: str, migration_id: str, *, resource: EditableDep, ctx: SpaceRequestDep
) -> MigrationOut:
    """回填失败后重试：从上次的游标继续，已写好的向量保留。"""
    migration = await service.retry_migration(ctx, _target(resource), migration_id)
    return MigrationOut.from_row(migration)
