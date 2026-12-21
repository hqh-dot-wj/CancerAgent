"""换模型的知识库级转移（docs/design/knowledge-v1.md 第 9.2 节），接口和 worker 共用。

- 加锁顺序（第 7 节）：先锁知识库行（排他，lock_write_set(mode="update")），再锁迁移行；向量写入是
  「知识库共享 → 文档共享」，两边不会互相等成环。
- 切换、回滚都是一条带完整性条件的 UPDATE：新的服务空间缺任何一个在服务分块的向量都不切。
- 这里的 apply_* 只改两行、不提交、不写审计：接口在提交前写审计，worker（自动切换、到期退役）
  只记日志（第 12 节）。提交之后由调用方投递后续任务。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    Select,
    and_,
    exists,
    func,
    literal,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge.enums import DocumentStatus, MigrationStatus
from app.knowledge.errors import rollback_incomplete
from app.knowledge.ports import TaskQueue
from app.knowledge.spaces.state import FollowUp, MigrationEvent, next_status, retired_space
from app.knowledge.spaces.write_set import lock_write_set
from app.knowledge.tables import (
    ChunkTable,
    ChunkVectorTable,
    DocumentTable,
    KnowledgeBaseTable,
    SpaceMigrationTable,
)

__all__ = [
    "LockedBase",
    "apply_cancel",
    "apply_retire",
    "apply_rollback",
    "apply_switch",
    "has_vector",
    "lock_base",
    "missing_vectors",
    "release",
    "rewind",
    "send_followups",
    "serving_chunks",
    "utcnow",
]

logger = logging.getLogger(__name__)

_KB = KnowledgeBaseTable


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class LockedBase:
    id: uuid.UUID
    status: str
    space_id: int
    pending_space_id: int | None
    previous_space_id: int | None


async def send_followups(queue: TaskQueue, followups: Sequence[FollowUp]) -> None:
    """投递失败只记日志：数据库是事实来源，巡检会补投。"""
    for item in followups:
        if not await queue.send(item.name, item.args, countdown=item.countdown):
            logger.warning("换模型任务投递失败，等巡检补投: %s %s", item.name, item.args)


async def lock_base(session: AsyncSession, kb_id: uuid.UUID) -> LockedBase | None:
    """排他锁住知识库行，再读出换模型要用的列；库不存在时返回 None。"""
    if await lock_write_set(session, kb_id, mode="update") is None:
        return None
    stmt = select(
        _KB.id, _KB.status, _KB.space_id, _KB.pending_space_id, _KB.previous_space_id
    ).where(_KB.id == kb_id)
    row = (await session.execute(stmt)).one()
    return LockedBase(**row._asdict())


def has_vector(space_id: int) -> ColumnElement[bool]:
    """外层 kb_chunk 的这一行在这个空间里有 content_sha 一致的向量。

    写父表加 space_id 条件，由分区裁剪落到这个空间的分区（和 vectors.missing_chunks 一样）。
    """
    chunk, vec = ChunkTable, ChunkVectorTable
    return exists().where(
        vec.space_id == space_id,
        vec.chunk_id == chunk.id,
        vec.content_sha == chunk.content_sha,
    )


def serving_chunks[*Ts](stmt: Select[*Ts], kb_id: uuid.UUID) -> Select[*Ts]:
    """给以 kb_chunk 为主表的查询限定为库里在服务的分块：文档不在删除中，分块属于文档当前的
    active_version（停用的也算）。

    换模型的完整性只看它（和 missing_chunks(serving_only=True) 同一口径）：首次入库就失败的文档
    没有可服务的版本，不挡切换；入库中的新版本由写集合保证写进目标空间。
    """
    chunk, doc = ChunkTable, DocumentTable
    return stmt.join(doc, doc.id == chunk.document_id).where(
        chunk.kb_id == kb_id,
        doc.status != DocumentStatus.DELETING.value,
        chunk.doc_version == doc.active_version,
    )


def missing_vectors(kb_id: uuid.UUID, space_id: int) -> ColumnElement[bool]:
    """有在服务的分块在这个空间里缺向量：切换、回滚共用的完整性条件（取反后放进 UPDATE）。"""
    chunks = select(literal(1)).select_from(ChunkTable)
    return serving_chunks(chunks, kb_id).where(~has_vector(space_id)).exists()


async def _serve_space(
    session: AsyncSession,
    kb_id: uuid.UUID,
    *,
    current: int,
    target: int,
    condition: ColumnElement[bool],
) -> bool:
    """服务空间从 current 换成 target，current 留作保留期空间；target 缺向量时不改、返回 False。"""
    stmt = (
        update(_KB)
        .where(_KB.id == kb_id, _KB.space_id == current, condition, ~missing_vectors(kb_id, target))
        .values(
            space_id=target,
            previous_space_id=current,
            pending_space_id=None,
            version=_KB.version + 1,
            updated_at=func.now(),
        )
        .execution_options(synchronize_session=False)
    )
    result = cast(CursorResult[Any], await session.execute(stmt))
    return result.rowcount > 0


async def _clear_space(session: AsyncSession, kb_id: uuid.UUID, field: str, space_id: int) -> None:
    """只在这一列还是这个空间时清空：和迁移记录对不上时不动知识库，向量清理另有写集合兜底。"""
    column = getattr(_KB, field)
    stmt = (
        update(_KB)
        .where(_KB.id == kb_id, column == space_id)
        .values({field: None, "version": _KB.version + 1, "updated_at": func.now()})
        .execution_options(synchronize_session=False)
    )
    await session.execute(stmt)


def release(migration: SpaceMigrationTable) -> None:
    """放掉租约：正在跑的 worker 凭旧令牌提交时会落空，自己停下。"""
    migration.lease_token = None
    migration.lease_until = None


def _close(migration: SpaceMigrationTable, status: MigrationStatus) -> None:
    migration.status = status.value
    migration.finished_at = utcnow()
    release(migration)


def rewind(migration: SpaceMigrationTable) -> None:
    """校验或切换发现新空间缺向量：回到回填，从头再扫一轮。"""
    migration.status = next_status(migration.status, MigrationEvent.INCOMPLETE).value
    migration.cursor_chunk_id = None
    migration.sweep_round += 1
    release(migration)


async def apply_switch(
    session: AsyncSession,
    migration: SpaceMigrationTable,
    *,
    switched_by: str | None,
    retention_days: int,
) -> bool:
    """第 9.2 节那条带条件的切换。成功时进 switched；新空间缺向量时退回 backfilling，返回 False，
    由调用方提交后投递回填。调用方已按顺序锁好知识库行和迁移行。"""
    switched_status = next_status(migration.status, MigrationEvent.SWITCH)
    serving = _KB.pending_space_id == migration.to_space_id
    if not await _serve_space(
        session,
        migration.kb_id,
        current=migration.from_space_id,
        target=migration.to_space_id,
        condition=serving,
    ):
        rewind(migration)
        return False
    now = utcnow()
    migration.status = switched_status.value
    migration.switched_by = switched_by
    migration.switched_at = now
    migration.retire_after = now + timedelta(days=retention_days)
    release(migration)
    return True


async def apply_rollback(
    session: AsyncSession, migration: SpaceMigrationTable, *, retention_days: int
) -> None:
    """服务空间切回旧空间、新空间留作保留期空间；同样要求旧空间里分块全有向量，否则 409。"""
    rolled_status = next_status(migration.status, MigrationEvent.ROLLBACK)
    kept = and_(_KB.previous_space_id == migration.from_space_id, _KB.pending_space_id.is_(None))
    if not await _serve_space(
        session,
        migration.kb_id,
        current=migration.to_space_id,
        target=migration.from_space_id,
        condition=kept,
    ):
        raise rollback_incomplete()
    migration.status = rolled_status.value
    migration.retire_after = utcnow() + timedelta(days=retention_days)


async def apply_retire(session: AsyncSession, migration: SpaceMigrationTable) -> int:
    """退役：清掉保留期空间，返回要清理向量的空间。到没到 retire_after 由调用方判断。"""
    retired_status = next_status(migration.status, MigrationEvent.RETIRE)
    space_id = retired_space(
        migration.status,
        from_space_id=migration.from_space_id,
        to_space_id=migration.to_space_id,
    )
    await _clear_space(session, migration.kb_id, "previous_space_id", space_id)
    _close(migration, retired_status)
    return space_id


async def apply_cancel(session: AsyncSession, migration: SpaceMigrationTable) -> int:
    """取消：目标空间移出写集合，返回要清理向量的空间。之后回填的写入一律被写集合拒绝。"""
    canceled_status = next_status(migration.status, MigrationEvent.CANCEL)
    await _clear_space(session, migration.kb_id, "pending_space_id", migration.to_space_id)
    _close(migration, canceled_status)
    return migration.to_space_id
