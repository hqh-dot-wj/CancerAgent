"""换模型接口的服务（docs/design/knowledge-v1.md 第 9.2、11.5、12 节）：发起、切换、回滚、退役、
取消、重试，以及列表与详情。

每个写动作：先锁知识库行、再锁迁移行（transitions.py），按状态机检查，改两行；成功时审计和业务
写在同一个事务，提交之后才投递后续任务；业务规则拒绝（400、409）记一条失败审计。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

from sqlalchemy import exists, func, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import AuditEvent, AuditSink, record_rejection
from app.core.config import Settings
from app.core.errors import AppError
from app.core.pagination import (
    CursorPage,
    CursorPayload,
    capped_count,
    decode_cursor,
    encode_cursor,
)
from app.iam.errors import bad_request
from app.iam.permissions import ResourceType
from app.iam.resource_deps import resource_not_found
from app.knowledge.enums import KnowledgeBaseStatus, MigrationStatus
from app.knowledge.errors import (
    embedding_space_not_found,
    eval_force_reason_required,
    knowledge_base_deleting,
    migration_active,
    migration_incomplete,
    migration_not_found,
    space_same_as_current,
)
from app.knowledge.ports import ModelHubPort, TaskQueue, UsageReader
from app.knowledge.schemas.spaces import MigrationOut, MigrationStartIn
from app.knowledge.spaces.progress import open_migration_costs
from app.knowledge.spaces.state import (
    EVAL_METRICS_KEY,
    OPEN_STATUSES,
    FollowUp,
    MigrationEvent,
    backfill_followup,
    next_status,
    purge_followup,
)
from app.knowledge.spaces.transitions import (
    LockedBase,
    apply_cancel,
    apply_retire,
    apply_rollback,
    apply_switch,
    lock_base,
    release,
    send_followups,
    serving_chunks,
)
from app.knowledge.tables import ChunkTable, KnowledgeBaseTable, SpaceMigrationTable
from app.knowledge.vectors import SpaceLayout, ensure_space_partition

__all__ = [
    "KbTarget",
    "SpaceRequest",
    "SwitchResult",
    "cancel_migration",
    "get_migration",
    "list_migrations",
    "retire_migration",
    "retry_migration",
    "rollback_migration",
    "start_migration",
    "switch_migration",
]

AUDIT_CATEGORY = "knowledge"
ACTION_PREFIX = "knowledge.space_migration."
# 记失败审计的业务规则拒绝；404 不记
_REJECTION_STATUSES = frozenset({HTTPStatus.BAD_REQUEST, HTTPStatus.CONFLICT})

_KB = KnowledgeBaseTable
_M = SpaceMigrationTable


@dataclass(frozen=True, slots=True)
class KbTarget:
    """守卫放行的知识库：id，以及写进审计资源列的名称。"""

    id: uuid.UUID
    name: str


@dataclass(frozen=True, slots=True)
class SpaceRequest:
    """一次接口调用的依赖：请求级会话（和守卫、审计是同一个）、审计、队列、配置、操作人。"""

    session: AsyncSession
    audit: AuditSink
    queue: TaskQueue
    settings: Settings
    actor_id: str

    @property
    def retention_days(self) -> int:
        return self.settings.knowledge_space_retention_days


@dataclass(frozen=True, slots=True)
class SwitchResult:
    """rejection 不为空：新空间缺向量，迁移已退回回填并提交，接口照常按 409 返回它。"""

    migration: SpaceMigrationTable
    rejection: AppError | None = None


# ---------------------------------------------------------------- 加锁、审计、提交


def _event(kb: KbTarget, action: str, summary: Mapping[str, Any]) -> AuditEvent:
    return AuditEvent(
        action=ACTION_PREFIX + action,
        category=AUDIT_CATEGORY,
        resource_type=ResourceType.KNOWLEDGE_BASE.value,
        resource_id=str(kb.id),
        resource_name=kb.name,
        summary=summary,
    )


def _summary(migration: SpaceMigrationTable, **extra: Any) -> dict[str, Any]:
    return {
        "migration_id": str(migration.id),
        "from_space_id": migration.from_space_id,
        "to_space_id": migration.to_space_id,
        **extra,
    }


@asynccontextmanager
async def _rejections_audited(req: SpaceRequest, event: AuditEvent) -> AsyncIterator[None]:
    """业务规则拒绝（400、409）记一条该动作的失败审计：独立事务写入，请求随后回滚也不丢。"""
    try:
        yield
    except AppError as exc:
        if exc.status_code in _REJECTION_STATUSES:
            await record_rejection(req.audit, event, error_code=exc.code)
        raise


async def _commit(
    req: SpaceRequest,
    event: AuditEvent,
    migration: SpaceMigrationTable,
    followups: Sequence[FollowUp] = (),
) -> SpaceMigrationTable:
    """审计和业务写同一个事务；提交之后才投递后续任务。"""
    await req.audit.record(event)
    await req.session.commit()
    await send_followups(req.queue, followups)
    return migration


def _parse_id(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


async def _lock_open_base(session: AsyncSession, kb_id: uuid.UUID) -> LockedBase:
    base = await lock_base(session, kb_id)
    if base is None:
        raise resource_not_found()
    if base.status != KnowledgeBaseStatus.ACTIVE.value:
        raise knowledge_base_deleting()
    return base


async def _lock_migration(
    req: SpaceRequest, kb: KbTarget, migration_id: str
) -> SpaceMigrationTable:
    """先锁知识库行，再锁迁移行；迁移不属于这个库时和不存在一样返回 404。"""
    parsed = _parse_id(migration_id)
    if parsed is None:
        raise migration_not_found()
    await _lock_open_base(req.session, kb.id)
    stmt = (
        select(_M)
        .where(_M.id == parsed, _M.kb_id == kb.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    migration = (await req.session.execute(stmt)).scalar_one_or_none()
    if migration is None:
        raise migration_not_found()
    return migration


# ---------------------------------------------------------------- 发起


async def _target_layout(model_hub: ModelHubPort, space_id: int) -> SpaceLayout:
    space = await model_hub.get_embedding_space(space_id)
    if space is None:
        raise embedding_space_not_found(space_id)
    return SpaceLayout.from_space(space)


async def _has_open_migration(session: AsyncSession, kb_id: uuid.UUID) -> bool:
    open_values = [status.value for status in OPEN_STATUSES]
    stmt = select(exists().where(_M.kb_id == kb_id, _M.status.in_(open_values)))
    return bool((await session.execute(stmt)).scalar_one())


async def _check_startable(session: AsyncSession, base: LockedBase, target: int) -> None:
    if target == base.space_id:
        raise space_same_as_current()
    occupied = base.pending_space_id is not None or base.previous_space_id is not None
    if occupied or await _has_open_migration(session, base.id):
        raise migration_active()


async def _insert_migration(
    req: SpaceRequest, base: LockedBase, body: MigrationStartIn
) -> SpaceMigrationTable:
    # 进度按在服务的分块算，和回填、校验同一口径
    chunks = select(func.count()).select_from(ChunkTable)
    total = await req.session.execute(serving_chunks(chunks, base.id))
    migration = _M(
        kb_id=base.id,
        from_space_id=base.space_id,
        to_space_id=body.target_space_id,
        status=MigrationStatus.PREPARING.value,
        auto_switch=body.auto_switch,
        total_chunks=int(total.scalar_one()),
        created_by=req.actor_id,
    )
    req.session.add(migration)
    stmt = (
        update(_KB)
        .where(_KB.id == base.id, _KB.pending_space_id.is_(None), _KB.previous_space_id.is_(None))
        .values(
            pending_space_id=body.target_space_id,
            version=_KB.version + 1,
            updated_at=func.now(),
        )
        .execution_options(synchronize_session=False)
    )
    await req.session.execute(stmt)
    await req.session.flush()
    return migration


async def start_migration(
    req: SpaceRequest, kb: KbTarget, model_hub: ModelHubPort, body: MigrationStartIn
) -> SpaceMigrationTable:
    """发起：建分区 → 插入迁移行（preparing）→ 设置 pending_space_id → 提交 → 投递回填。"""
    event = _event(kb, "start", {"to_space_id": body.target_space_id})
    async with _rejections_audited(req, event):
        layout = await _target_layout(model_hub, body.target_space_id)
        # 建分区单独提交：DDL 会短暂锁住向量父表，和知识库行锁放进同一个事务，可能和向量写入等成环
        await ensure_space_partition(req.session, layout)
        await req.session.commit()
        base = await _lock_open_base(req.session, kb.id)
        await _check_startable(req.session, base, body.target_space_id)
        migration = await _insert_migration(req, base, body)
    summary = _summary(migration, auto_switch=migration.auto_switch)
    followups = [backfill_followup(migration.id)]
    return await _commit(req, replace(event, summary=summary), migration, followups)


# ---------------------------------------------------------------- 切换、回滚、退役、取消、重试


async def switch_migration(
    req: SpaceRequest, kb: KbTarget, migration_id: str, force_reason: str | None
) -> SwitchResult:
    """评测不达标时要填理由；新空间缺向量时退回回填并提交，返回 409 SPACE_MIGRATION_INCOMPLETE。"""
    event = _event(kb, "switch", {"migration_id": migration_id})
    async with _rejections_audited(req, event):
        migration = await _lock_migration(req, kb, migration_id)
        next_status(migration.status, MigrationEvent.SWITCH)
        forced = migration.eval_passed is False
        if forced and not force_reason:
            raise eval_force_reason_required()
        switched = await apply_switch(
            req.session, migration, switched_by=req.actor_id, retention_days=req.retention_days
        )
    if not switched:
        error = migration_incomplete()
        await req.session.commit()
        failed = replace(event, summary=_summary(migration))
        await record_rejection(req.audit, failed, error_code=error.code)
        await send_followups(req.queue, [backfill_followup(migration.id)])
        return SwitchResult(migration, rejection=error)
    migration.force_reason = force_reason if forced else None
    summary = _summary(migration, forced=forced, eval_passed=migration.eval_passed)
    if forced:
        report = migration.eval_report or {}
        summary |= {"force_reason": force_reason, "eval": report.get(EVAL_METRICS_KEY)}
    await _commit(req, replace(event, summary=summary), migration)
    return SwitchResult(migration)


async def rollback_migration(
    req: SpaceRequest, kb: KbTarget, migration_id: str
) -> SpaceMigrationTable:
    event = _event(kb, "rollback", {"migration_id": migration_id})
    async with _rejections_audited(req, event):
        migration = await _lock_migration(req, kb, migration_id)
        await apply_rollback(req.session, migration, retention_days=req.retention_days)
    return await _commit(req, replace(event, summary=_summary(migration)), migration)


async def retire_migration(
    req: SpaceRequest, kb: KbTarget, migration_id: str
) -> SpaceMigrationTable:
    """提前退役：不等 retire_after，保留期空间立即移出写集合并清理向量。"""
    event = _event(kb, "retire", {"migration_id": migration_id})
    async with _rejections_audited(req, event):
        migration = await _lock_migration(req, kb, migration_id)
        purged = await apply_retire(req.session, migration)
    summary = _summary(migration, purged_space_id=purged)
    followups = [purge_followup(kb.id, purged)]
    return await _commit(req, replace(event, summary=summary), migration, followups)


async def cancel_migration(
    req: SpaceRequest, kb: KbTarget, migration_id: str
) -> SpaceMigrationTable:
    event = _event(kb, "cancel", {"migration_id": migration_id})
    async with _rejections_audited(req, event):
        migration = await _lock_migration(req, kb, migration_id)
        purged = await apply_cancel(req.session, migration)
    summary = _summary(migration, purged_space_id=purged)
    followups = [purge_followup(kb.id, purged)]
    return await _commit(req, replace(event, summary=summary), migration, followups)


async def retry_migration(
    req: SpaceRequest, kb: KbTarget, migration_id: str
) -> SpaceMigrationTable:
    """失败后重试：回到回填，游标不动；已经写好的向量都保留，反连接会跳过它们。"""
    event = _event(kb, "retry", {"migration_id": migration_id})
    async with _rejections_audited(req, event):
        migration = await _lock_migration(req, kb, migration_id)
        migration.status = next_status(migration.status, MigrationEvent.RETRY).value
        migration.error_code = None
        migration.error_detail = None
        release(migration)
    followups = [backfill_followup(migration.id)]
    return await _commit(req, replace(event, summary=_summary(migration)), migration, followups)


# ---------------------------------------------------------------- 列表、详情


def _decode_after(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    """游标解不开、或排序键不是时间与 uuid 时 400 INVALID_CURSOR。"""
    if not cursor:
        return None
    payload = decode_cursor(cursor)
    try:
        return datetime.fromisoformat(payload.sort_value), uuid.UUID(payload.id)
    except ValueError as exc:
        raise bad_request(
            "INVALID_CURSOR", "分页游标无效", "无法解析请求传入的分页 cursor 参数"
        ) from exc


def _encode_after(row: SpaceMigrationTable) -> str:
    return encode_cursor(CursorPayload(sort_value=row.created_at.isoformat(), id=str(row.id)))


async def list_migrations(
    session: AsyncSession,
    kb_id: uuid.UUID,
    *,
    cursor: str | None,
    limit: int,
    usage: UsageReader,
) -> CursorPage[MigrationOut]:
    """按发起时间倒序翻页；花费只给未结束的那一条（spaces/progress.py），一次用量查询。"""
    after = _decode_after(cursor)
    scope = _M.kb_id == kb_id
    total, capped = await capped_count(session, select(_M.id).where(scope))
    stmt = select(_M).where(scope)
    if after is not None:
        stmt = stmt.where(tuple_(_M.created_at, _M.id) < tuple_(*after))
    stmt = stmt.order_by(_M.created_at.desc(), _M.id.desc()).limit(limit + 1)
    rows = list((await session.execute(stmt)).scalars().all())
    page, has_more = rows[:limit], len(rows) > limit
    now = datetime.now(UTC)
    costs = await open_migration_costs(usage, page, now)
    return CursorPage[MigrationOut](
        items=[MigrationOut.from_row(row, now=now, cost_cny=costs.get(row.id)) for row in page],
        next_cursor=_encode_after(page[-1]) if has_more and page else None,
        has_more=has_more,
        total=total,
        total_capped=capped,
    )


async def get_migration(
    session: AsyncSession, kb_id: uuid.UUID, migration_id: str
) -> SpaceMigrationTable:
    """迁移不属于这个库时和不存在一样返回 404：路径里的库已经过守卫，迁移 id 不能借道越权。"""
    parsed = _parse_id(migration_id)
    if parsed is None:
        raise migration_not_found()
    stmt = select(_M).where(_M.id == parsed, _M.kb_id == kb_id)
    migration = (await session.execute(stmt)).scalar_one_or_none()
    if migration is None:
        raise migration_not_found()
    return migration
