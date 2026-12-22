"""知识库服务（docs/design/knowledge-v1.md 第 6.4、11.1、12 节），以及文档、术语服务共用的部分。

共用部分：请求上下文、审计事件、锁知识库行。游标分页在 paging.py，按名投递任务在 dispatch.py。

- 守卫挂在路由上（require_resource / require_permission），走到这里时登录人已有所需动作；
- 删除中的知识库，资源解析器按「不存在」处理（守卫 404）；过了守卫才开始删除的（并发），
  写操作读到状态后报 409 KNOWLEDGE_BASE_DELETING；
- 要投递任务的写操作：写库和审计 → 提交 → 投递。投递失败只记日志，巡检按表状态补投；
- 加锁顺序同第 7 节：知识库级变更只锁知识库（排他）；往库里加文档、改一批文档时，
  先锁知识库（共享）再按 id 顺序锁文档，和写向量的顺序一致，不会死锁。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Any

from fastapi import Depends
from sqlalchemy import String, cast, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditSink, record_rejection
from app.core.config import Settings
from app.core.errors import AppError
from app.core.pagination import CursorPage
from app.core.utils import utcnow, uuid7
from app.iam.authz import allowed_actions
from app.iam.deps import AuditSinkDep, DbSessionDep, PrincipalDep
from app.iam.permissions import ResourceType
from app.iam.ports import GrantStore
from app.iam.principal import Principal
from app.iam.resource_deps import AuthorizedResource, batch_allowed_actions, resource_not_found
from app.iam.resources import ResourceRef
from app.iam.visibility import visible_condition
from app.knowledge import task_names
from app.knowledge.counts import refresh_kb_counts_after_commit
from app.knowledge.deps import KnowledgeSettingsDep
from app.knowledge.dispatch import dispatch, dispatch_each
from app.knowledge.enums import DocumentStage, DocumentStatus, KnowledgeBaseStatus
from app.knowledge.errors import embedding_space_not_found, knowledge_base_deleting
from app.knowledge.figure_settings import figure_create_error, figure_update_error
from app.knowledge.model_access import MODEL_FIELDS, ModelAccess
from app.knowledge.paging import name_filter, newest_first_page, time_cursor
from app.knowledge.ports import ModelHubPort, TaskQueue
from app.knowledge.schemas.bases import (
    KbModelDefaultsOut,
    KnowledgeBaseCreateIn,
    KnowledgeBaseOut,
    KnowledgeBaseUpdateIn,
    ReindexQueuedOut,
)
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.knowledge.vectors import SpaceLayout, ensure_space_partition

KNOWLEDGE_CATEGORY = "knowledge"
KB_RESOURCE = ResourceType.KNOWLEDGE_BASE
_ACTIVE = KnowledgeBaseStatus.ACTIVE.value
_READY = DocumentStatus.READY.value

# 每个阶段对应的任务：重试、重建按文档所处的阶段投递
STAGE_TASKS: Mapping[DocumentStage, str] = MappingProxyType(
    {
        DocumentStage.PARSE: task_names.PARSE_DOCUMENT,
        DocumentStage.OCR: task_names.OCR_SUBMIT_DOCUMENT,
        DocumentStage.FIGURE: task_names.DESCRIBE_FIGURES,
        DocumentStage.CHUNK: task_names.CHUNK_DOCUMENT,
        DocumentStage.EMBED: task_names.EMBED_DOCUMENT,
    }
)
# 审计里记前后值的字段；描述、策略对象只记字段名
_SCALAR_FIELDS = frozenset(
    {
        "name",
        "parse_mode",
        "allow_external_parse",
        "access_controlled",
        "ocr_model_or_route",
        "rerank_model_or_route",
        "figure_mode",
        "figure_model_or_route",
        "figure_max_per_document",
        "query_model_or_route",
    }
)


# ---------------------------------------------------------------- 请求上下文与审计


@dataclass(frozen=True, slots=True)
class KnowledgeContext:
    """一次知识库写请求：操作人、请求事务、审计、配置，和守卫用的是同一个数据库会话。"""

    principal: Principal
    session: AsyncSession
    audit: AuditSink
    settings: Settings


async def knowledge_context(
    *,
    principal: PrincipalDep,
    session: DbSessionDep,
    audit: AuditSinkDep,
    settings: KnowledgeSettingsDep,
) -> KnowledgeContext:
    """只做装配：动作由路由上的守卫先校验（同一请求内 principal 有缓存）。"""
    return KnowledgeContext(principal=principal, session=session, audit=audit, settings=settings)


KnowledgeContextDep = Annotated[KnowledgeContext, Depends(knowledge_context)]


def kb_ref(row: KnowledgeBaseTable) -> ResourceRef:
    return ResourceRef(KB_RESOURCE, str(row.id), owner_id=row.owner_id, name=row.name)


def kb_event(
    ctx: KnowledgeContext, action: str, ref: ResourceRef, summary: Mapping[str, Any]
) -> AuditEvent:
    """资源列是知识库；文档、术语的 id 放进 summary（第 12 节）。"""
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
        category=KNOWLEDGE_CATEGORY,
        resource_type=KB_RESOURCE.value,
        resource_id=ref.resource_id,
        resource_name=ref.name,
        summary=dict(summary),
        actor=actor,
    )


async def record_kb_event(
    ctx: KnowledgeContext, action: str, ref: ResourceRef, summary: Mapping[str, Any]
) -> None:
    """成功的写操作：和业务写在同一个事务里，回滚时一起回滚。"""
    await ctx.audit.record(kb_event(ctx, action, ref, summary))


async def reject(ctx: KnowledgeContext, error: AppError, event: AuditEvent) -> AppError:
    """被拒绝的写操作记一条失败审计（独立事务，请求回滚也不丢），返回 error 交给调用方抛出。"""
    await record_rejection(ctx.audit, event, error_code=error.code)
    return error


# ---------------------------------------------------------------- 知识库行


def kb_id_of(resource: AuthorizedResource) -> uuid.UUID:
    """守卫找到的资源 id：解析器只认合法 UUID，这里不会失败。"""
    return uuid.UUID(resource.ref.resource_id)


def _writable(row: KnowledgeBaseTable | None) -> KnowledgeBaseTable:
    if row is None:
        raise resource_not_found()
    if row.status != _ACTIVE:
        raise knowledge_base_deleting()
    return row


async def lock_kb(
    session: AsyncSession, kb_id: uuid.UUID, *, exclusive: bool
) -> KnowledgeBaseTable:
    """锁住知识库行：知识库级变更用排他锁，往库里加、改文档用共享锁（挡住并发删除）。"""
    stmt = (
        select(KnowledgeBaseTable)
        .where(KnowledgeBaseTable.id == kb_id)
        .with_for_update(read=not exclusive)
        .execution_options(populate_existing=True)
    )
    return _writable((await session.execute(stmt)).scalar_one_or_none())


async def ensure_kb_writable(session: AsyncSession, kb_id: uuid.UUID) -> None:
    """文档级变更只锁文档（第 7 节），知识库只读一下状态，挡住守卫之后才开始删除的库。"""
    stmt = select(KnowledgeBaseTable.status).where(KnowledgeBaseTable.id == kb_id)
    status = (await session.execute(stmt)).scalar_one_or_none()
    if status is None:
        raise resource_not_found()
    if status != _ACTIVE:
        raise knowledge_base_deleting()


def restart_values(stage: DocumentStage) -> dict[str, Any]:
    """文档从 stage 重新进入流水线：清掉失败原因、认领次数和租约。

    清租约：还拿着旧租约的 worker 凭令牌提交时影响 0 行，自己放弃后续动作（第 6.2 节）。
    这是新一次构建的开始：build_started_at 记为现在，各阶段时间清空（knowledge-admin-v2.md
    第 2.2 节）。
    """
    now = utcnow()
    return {
        "status": DocumentStatus.PROCESSING.value,
        "stage": stage.value,
        "attempts": 0,
        "lease_token": None,
        "lease_until": None,
        "error_code": None,
        "error_detail": None,
        "build_started_at": now,
        "ready_at": None,
        "stage_timings": {},
        "updated_at": now,
    }


# ---------------------------------------------------------------- 知识库接口


def model_defaults(settings: Settings) -> KbModelDefaultsOut:
    return KbModelDefaultsOut(
        ocr=bool(settings.knowledge_ocr_default_route),
        rerank=bool(settings.knowledge_rerank_default_route),
        figure=bool(settings.knowledge_figure_default_route),
    )


async def list_knowledge_bases(
    ctx: KnowledgeContext,
    store: GrantStore,
    *,
    q: str | None,
    cursor: str | None,
    limit: int,
    action: str | None = None,
) -> CursorPage[KnowledgeBaseOut]:
    """管理列表口径：所有者、有任一级授权，或持有 manage_any / read_any。删除中的不列出。

    action=use（智能体选知识库用）只留能用的：所有者或被授了「使用」及以上（agent-v1.md 18.4）。
    """
    table = KnowledgeBaseTable
    conditions = [
        table.status == _ACTIVE,
        visible_condition(
            ctx.principal,
            KB_RESOURCE,
            id_column=cast(table.id, String),
            owner_column=table.owner_id,
            action=action,
        ),
    ]
    matched = name_filter(table.name, q)
    if matched is not None:
        conditions.append(matched)
    page = await newest_first_page(
        ctx.session,
        table,
        conditions,
        keys=(table.created_at, table.id),
        cursor=cursor,
        limit=limit,
    )
    actions = await batch_allowed_actions(ctx.principal, store, [kb_ref(row) for row in page.rows])
    items = [KnowledgeBaseOut.from_row(row, actions[str(row.id)]) for row in page.rows]
    return page.to_page(items, lambda row: time_cursor(row.created_at, row.id))


async def create_knowledge_base(
    ctx: KnowledgeContext,
    data: KnowledgeBaseCreateIn,
    *,
    model_hub: ModelHubPort,
    access: ModelAccess,
) -> KnowledgeBaseOut:
    """向量空间的模型和库上选的模型都要有「使用」（model_access.py），否则 403。"""
    allow_external = data.allow_external_parse
    if allow_external is None:
        allow_external = ctx.settings.knowledge_default_allow_external_parse
    figure_error = await figure_create_error(data, allow_external, ctx.settings, model_hub)
    if figure_error is not None:
        raise figure_error
    space = await model_hub.get_embedding_space(data.space_id)
    if space is None:
        raise embedding_space_not_found(data.space_id)
    await access.ensure_usable([space.model_id, *(getattr(data, name) for name in MODEL_FIELDS)])
    # 在业务写之前建好分区：DDL 会短暂锁住父表，和后面的写同一个事务、尽快提交
    await ensure_space_partition(ctx.session, SpaceLayout.from_space(space))
    row = KnowledgeBaseTable(
        id=uuid7(),
        name=data.name,
        description=data.description,
        owner_id=ctx.principal.user_id,
        status=_ACTIVE,
        space_id=space.id,
        parse_mode=data.parse_mode.value,
        allow_external_parse=allow_external,
        ocr_model_or_route=data.ocr_model_or_route,
        rerank_model_or_route=data.rerank_model_or_route,
        figure_mode=data.figure_mode.value,
        figure_model_or_route=data.figure_model_or_route,
        figure_max_per_document=data.figure_max_per_document,
        query_model_or_route=data.query_model_or_route,
        chunk_policy=data.chunk_policy.model_dump(mode="json"),
        retrieval_defaults=data.retrieval_defaults.model_dump(mode="json"),
        access_controlled=data.access_controlled,
        term_version=0,
        chunk_count=0,
        document_count=0,
    )
    ctx.session.add(row)
    await ctx.session.flush()
    ref = kb_ref(row)
    summary = {
        "space_id": row.space_id,
        "parse_mode": row.parse_mode,
        "allow_external_parse": allow_external,
        "figure_mode": row.figure_mode,
    }
    await record_kb_event(ctx, "knowledge.base.create", ref, summary)
    return KnowledgeBaseOut.from_row(row, allowed_actions(ctx.principal, ref, None))


async def get_knowledge_base(
    session: AsyncSession, resource: AuthorizedResource
) -> KnowledgeBaseOut:
    row = await session.get(KnowledgeBaseTable, kb_id_of(resource))
    if row is None or row.status != _ACTIVE:
        raise resource_not_found()
    return KnowledgeBaseOut.from_row(row, resource.actions)


def _update_summary(row: KnowledgeBaseTable, changed: Mapping[str, Any]) -> dict[str, Any]:
    """改了哪些字段；短的标量字段带上前后值，描述和策略只记字段名。"""
    changes = {
        name: {"from": getattr(row, name), "to": value}
        for name, value in changed.items()
        if name in _SCALAR_FIELDS
    }
    return {"fields": sorted(changed), "changes": changes}


async def update_knowledge_base(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    data: KnowledgeBaseUpdateIn,
    *,
    model_hub: ModelHubPort,
    access: ModelAccess,
) -> KnowledgeBaseOut:
    """只写真正变了的字段；什么都没变时不写库、不记审计。图片设置不合规时记一条失败审计。

    改了 OCR、重排等模型时，新选的要有「使用」，否则 403；没改的模型不查。
    """
    row = await lock_kb(ctx.session, kb_id_of(resource), exclusive=True)
    changed = {
        name: value for name, value in data.column_values().items() if getattr(row, name) != value
    }
    figure_error = await figure_update_error(row, changed, ctx.settings, model_hub)
    if figure_error is not None:
        event = kb_event(ctx, "knowledge.base.update", kb_ref(row), _update_summary(row, changed))
        raise await reject(ctx, figure_error, event)
    await access.ensure_usable(changed.get(name) for name in MODEL_FIELDS)
    if changed:
        summary = _update_summary(row, changed)
        for name, value in changed.items():
            setattr(row, name, value)
        row.version += 1
        await ctx.session.flush()
        await record_kb_event(ctx, "knowledge.base.update", kb_ref(row), summary)
    return KnowledgeBaseOut.from_row(row, resource.actions)


async def delete_knowledge_base(
    ctx: KnowledgeContext, resource: AuthorizedResource, *, queue: TaskQueue
) -> None:
    """标成 deleting，交给 purge_knowledge_base 清理文档、授权行，最后删除知识库行。"""
    row = await lock_kb(ctx.session, kb_id_of(resource), exclusive=True)
    row.status = KnowledgeBaseStatus.DELETING.value
    row.version += 1
    await ctx.session.flush()
    summary = {"document_count": row.document_count, "chunk_count": row.chunk_count}
    await record_kb_event(ctx, "knowledge.base.delete", kb_ref(row), summary)
    await ctx.session.commit()
    await dispatch(queue, task_names.PURGE_KNOWLEDGE_BASE, row.id)


async def reindex_knowledge_base(
    ctx: KnowledgeContext,
    resource: AuthorizedResource,
    *,
    reparse: bool,
    queue: TaskQueue,
) -> ReindexQueuedOut:
    """库里所有 ready 的文档重新进入流水线；旧版本照常提供检索，直到新版本收尾。"""
    kb = await lock_kb(ctx.session, kb_id_of(resource), exclusive=False)
    stage = DocumentStage.PARSE if reparse else DocumentStage.CHUNK
    doc = DocumentTable
    # 子查询按 id 顺序加锁，和写向量锁文档的顺序一致；直接 UPDATE 的加锁顺序不确定，可能死锁
    ready = (
        select(doc.id)
        .where(doc.kb_id == kb.id, doc.status == _READY)
        .order_by(doc.id)
        .with_for_update()
    )
    stmt = (
        update(doc)
        .where(doc.id.in_(ready), doc.status == _READY)
        .values(**restart_values(stage))
        .returning(doc.id)
        .execution_options(synchronize_session=False)
    )
    ids = list((await ctx.session.execute(stmt)).scalars().all())
    summary = {"reparse": reparse, "queued": len(ids)}
    await record_kb_event(ctx, "knowledge.base.reindex", kb_ref(kb), summary)
    await refresh_kb_counts_after_commit(ctx.session, kb.id)  # 处理中的文档数变了
    await dispatch_each(queue, STAGE_TASKS[stage], ids)
    return ReindexQueuedOut(queued=len(ids))
