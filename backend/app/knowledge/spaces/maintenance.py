"""换模型的向量清理与巡检（docs/design/knowledge-v1.md 第 9.2、9.3 节），在 worker 里执行。

- 清理：delete_space_vectors 分批删到 0；空间还在写集合里时它自己拒绝，服务空间不会被误删。
- 巡检（beat 每分钟一次）：租约过期、2 分钟没有更新的回填与校验补投任务；到期的保留期空间退役；
  已结束迁移留下的残留向量补投清理（清理任务投递丢了、中途断了，也能删干净）。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import ColumnElement, Select, and_, exists, func, or_, select, union_all, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.knowledge.enums import MIGRATION_FINISHED_STATUSES, KnowledgeBaseStatus
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.spaces.backfill import kb_active, lease_free
from app.knowledge.spaces.state import (
    REDISPATCH_TASKS,
    RETIRABLE_STATUSES,
    FollowUp,
    purge_followup,
    redispatch_task,
)
from app.knowledge.spaces.transitions import apply_retire, lock_base, send_followups
from app.knowledge.tables import ChunkVectorTable, KnowledgeBaseTable, SpaceMigrationTable
from app.knowledge.vectors import delete_space_vectors

__all__ = [
    "PURGE_BATCH_SIZE",
    "PURGE_BATCHES_PER_TASK",
    "PURGE_RESEND_AFTER",
    "RECONCILE_LIMIT",
    "STALE_AFTER",
    "ReconcileReport",
    "purge_space_vectors",
    "reconcile_space_migrations",
    "retire_due",
]

logger = logging.getLogger(__name__)

PURGE_BATCH_SIZE = 5000
# 一次任务最多删这么多批，删不完就重新投递自己，不占满任务的时限
PURGE_BATCHES_PER_TASK = 20
RECONCILE_LIMIT = 200
STALE_AFTER = timedelta(minutes=2)
# 已结束迁移的 updated_at 在这么久以内（刚退役、刚取消，或清理还在跑）时，不补投清理
PURGE_RESEND_AFTER = timedelta(minutes=10)

_M = SpaceMigrationTable
_KB = KnowledgeBaseTable
_VEC = ChunkVectorTable
_FINISHED = [status.value for status in MIGRATION_FINISHED_STATUSES]


# ---------------------------------------------------------------- 清理


async def _purge_batch(ctx: KnowledgeWorkerContext, kb_id: uuid.UUID, space_id: int) -> int:
    async with ctx.session_factory() as session:
        deleted = await delete_space_vectors(
            session, kb_id=kb_id, space_id=space_id, limit=PURGE_BATCH_SIZE
        )
        await session.commit()
    return deleted


async def _touch_finished(ctx: KnowledgeWorkerContext, kb_id: uuid.UUID, space_id: int) -> None:
    """清理还没删完：刷新涉及这个空间的已结束迁移的 updated_at，巡检在冷却期内不再补投一遍。"""
    stmt = (
        update(_M)
        .where(
            _M.kb_id == kb_id,
            _M.status.in_(_FINISHED),
            or_(_M.from_space_id == space_id, _M.to_space_id == space_id),
        )
        .values(updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    async with ctx.session_factory() as session:
        await session.execute(stmt)
        await session.commit()


async def purge_space_vectors(ctx: KnowledgeWorkerContext, kb_id: uuid.UUID, space_id: int) -> int:
    """purge_space_vectors：每批删 5000 行、各自提交，删完为止；返回本次删掉的行数。"""
    total = 0
    for _ in range(PURGE_BATCHES_PER_TASK):
        deleted = await _purge_batch(ctx, kb_id, space_id)
        total += deleted
        if deleted < PURGE_BATCH_SIZE:
            return total
    await _touch_finished(ctx, kb_id, space_id)
    await send_followups(ctx.queue, [purge_followup(kb_id, space_id)])
    return total


def _outside_write_set(space: InstrumentedAttribute[int]) -> ColumnElement[bool]:
    """不是服务空间、待切换空间、保留期空间：写集合之外的向量谁都不读，只可能是没删完的残留。"""
    return and_(
        space != _KB.space_id,
        space.is_distinct_from(_KB.pending_space_id),
        space.is_distinct_from(_KB.previous_space_id),
    )


def _leftover_side(space: InstrumentedAttribute[int]) -> Select[uuid.UUID, uuid.UUID, int]:
    """已结束迁移的一侧空间（from 或 to）：已出写集合、库在那里还有向量（EXISTS 走分区索引）。"""
    has_vectors = exists().where(_VEC.space_id == space, _VEC.kb_id == _M.kb_id)
    return (
        select(_M.id, _M.kb_id, space.label("space_id"))
        .join(_KB, _KB.id == _M.kb_id)
        .where(
            _M.status.in_(_FINISHED),
            _M.updated_at < func.now() - PURGE_RESEND_AFTER,
            _KB.status == KnowledgeBaseStatus.ACTIVE.value,
            _outside_write_set(space),
            has_vectors,
        )
    )


async def _resend_purges(ctx: KnowledgeWorkerContext) -> int:
    """残留向量补投清理，每轮最多 RECONCILE_LIMIT 个空间；返回补投的个数。

    补投前刷新迁移行的 updated_at 作冷却，UPDATE 里再判断一次冷却：两个巡检并发时不会重复补投。
    删除时 delete_space_vectors 会在锁住知识库行之后再查一次写集合，这期间被重新启用的空间不会被删。
    """
    pairs = union_all(_leftover_side(_M.from_space_id), _leftover_side(_M.to_space_id))
    async with ctx.session_factory() as session:
        rows = (await session.execute(pairs.limit(RECONCILE_LIMIT))).all()
        if not rows:
            return 0
        cooled = _M.updated_at < func.now() - PURGE_RESEND_AFTER
        touch = (
            update(_M)
            .where(_M.id.in_({row.id for row in rows}), cooled)
            .values(updated_at=func.now())
            .returning(_M.id)
            .execution_options(synchronize_session=False)
        )
        claimed = set((await session.execute(touch)).scalars())
        await session.commit()
    targets = sorted({(row.kb_id, row.space_id) for row in rows if row.id in claimed})
    await send_followups(ctx.queue, [purge_followup(kb_id, space) for kb_id, space in targets])
    return len(targets)


# ---------------------------------------------------------------- 巡检


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    redispatched: int
    retired: int
    purges_resent: int


async def _redispatch_stale(ctx: KnowledgeWorkerContext) -> int:
    """补投时刷新 updated_at：任务在队列里排队期间，下一轮巡检不会再投一遍。

    条件在外层 UPDATE 里再写一遍：两个巡检并发时，后到的那个等锁之后重新判断，不会重复补投。
    """
    stale = (
        _M.status.in_([status.value for status in REDISPATCH_TASKS]),
        lease_free(),
        _M.updated_at < func.now() - STALE_AFTER,
        kb_active(),
    )
    picked = select(_M.id).where(*stale).order_by(_M.updated_at).limit(RECONCILE_LIMIT)
    stmt = (
        update(_M)
        .where(_M.id.in_(picked.scalar_subquery()), *stale)
        .values(updated_at=func.now())
        .returning(_M.id, _M.status)
        .execution_options(synchronize_session=False)
    )
    async with ctx.session_factory() as session:
        rows = (await session.execute(stmt)).all()
        await session.commit()
    followups = [
        FollowUp(task, (str(row.id),))
        for row in rows
        if (task := redispatch_task(row.status)) is not None
    ]
    await send_followups(ctx.queue, followups)
    return len(followups)


async def _due_retirements(ctx: KnowledgeWorkerContext) -> list[tuple[uuid.UUID, uuid.UUID]]:
    stmt = (
        select(_M.kb_id, _M.id)
        .where(
            _M.status.in_([status.value for status in RETIRABLE_STATUSES]),
            _M.retire_after <= func.now(),
        )
        .order_by(_M.retire_after)
        .limit(RECONCILE_LIMIT)
    )
    async with ctx.session_factory() as session:
        rows = (await session.execute(stmt)).all()
    return [(row.kb_id, row.id) for row in rows]


async def _lock_due(session: AsyncSession, migration_id: uuid.UUID) -> SpaceMigrationTable | None:
    stmt = (
        select(_M)
        .where(
            _M.id == migration_id,
            _M.status.in_([status.value for status in RETIRABLE_STATUSES]),
            _M.retire_after <= func.now(),
        )
        .with_for_update()
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def retire_due(
    ctx: KnowledgeWorkerContext, kb_id: uuid.UUID, migration_id: uuid.UUID
) -> bool:
    """到期退役：先锁知识库行、再锁迁移行，确认仍在保留期且已到期；提交后投递清理。"""
    async with ctx.session_factory() as session:
        base = await lock_base(session, kb_id)
        migration = await _lock_due(session, migration_id) if base is not None else None
        if migration is None:
            await session.rollback()
            return False
        purged = await apply_retire(session, migration)
        await session.commit()
    logger.info("换模型保留期到期退役: migration=%s space=%s", migration_id, purged)
    await send_followups(ctx.queue, [purge_followup(kb_id, purged)])
    return True


async def _retire_isolated(
    ctx: KnowledgeWorkerContext, kb_id: uuid.UUID, migration_id: uuid.UUID
) -> bool:
    """一个库退役出错只记日志：不挡住排在它后面的库，下一轮巡检再试。"""
    try:
        return await retire_due(ctx, kb_id, migration_id)
    except Exception:
        logger.exception("换模型到期退役失败: migration=%s", migration_id)
        return False


async def reconcile_space_migrations(ctx: KnowledgeWorkerContext) -> ReconcileReport:
    """reconcile_space_migrations：补投卡住的任务，执行到期的退役，补投残留向量的清理。"""
    redispatched = await _redispatch_stale(ctx)
    retired = 0
    for kb_id, migration_id in await _due_retirements(ctx):
        retired += int(await _retire_isolated(ctx, kb_id, migration_id))
    purges = await _resend_purges(ctx)
    return ReconcileReport(redispatched=redispatched, retired=retired, purges_resent=purges)
