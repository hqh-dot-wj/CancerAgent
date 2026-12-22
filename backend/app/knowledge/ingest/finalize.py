"""收尾（docs/design/knowledge-v1.md 第 6.3 节），在向量化任务里、同一个事务里完成：

1. 凭租约锁住文档行（FOR UPDATE）；
2. 重新读写集合，只要还有空间缺这个版本的向量，就回到 embed；
3. 删除旧版本的段落，它的分块和向量随之级联删除；
4. 新版本分块和向量的 enabled 设为文档的 enabled；
5. active_version = build_version，status = ready。

文档级变更只锁文档、不锁知识库（第 7 节），写集合是不加锁读的：读完之后才开始的迁移，
由回填补齐这个版本的向量（回填扫的是整个库，切换前还会核对完整性）。
提交之后用独立的短事务刷新知识库的 chunk_count、document_count（app/knowledge/counts.py）。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from enum import StrEnum

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils import utcnow
from app.knowledge.counts import refresh_kb_counts
from app.knowledge.ingest.stages import StageClaim, complete_document, lock_claim
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.spaces.write_set import compute_write_set
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable, ParagraphTable
from app.knowledge.vectors import missing_chunks, set_document_vectors_enabled

__all__ = ["FinalizeOutcome", "finalize", "finalize_document"]

logger = logging.getLogger(__name__)


class FinalizeOutcome(StrEnum):
    READY = "ready"
    NEEDS_EMBED = "needs_embed"  # 写集合里还有空间缺向量（如刚开始了迁移），回到 embed
    LOST = "lost"  # 租约已失效，什么都没改


async def _read_write_set(session: AsyncSession, kb_id: uuid.UUID) -> tuple[int, ...] | None:
    kb = KnowledgeBaseTable
    stmt = select(kb.space_id, kb.pending_space_id, kb.previous_space_id).where(kb.id == kb_id)
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    space_id, pending_space_id, previous_space_id = row
    return compute_write_set(space_id, pending_space_id, previous_space_id)


async def _has_missing(
    session: AsyncSession, claim: StageClaim, version: int, write_set: Sequence[int]
) -> bool:
    for space_id in write_set:
        found = await missing_chunks(
            session,
            kb_id=claim.kb_id,
            space_id=space_id,
            document_id=claim.document_id,
            doc_version=version,
            limit=1,
        )
        if found:
            return True
    return False


async def finalize_document(session: AsyncSession, claim: StageClaim) -> FinalizeOutcome:
    """在调用方的事务里收尾；只有返回 READY 时调用方才提交。"""
    if not await lock_claim(session, claim):
        return FinalizeOutcome.LOST
    doc = DocumentTable
    stmt = select(doc.build_version, doc.enabled).where(doc.id == claim.document_id)
    build_version, enabled = (await session.execute(stmt)).one()
    write_set = await _read_write_set(session, claim.kb_id)
    if build_version is None or write_set is None:
        return FinalizeOutcome.LOST
    if await _has_missing(session, claim, build_version, write_set):
        return FinalizeOutcome.NEEDS_EMBED
    await session.execute(
        delete(ParagraphTable)
        .where(
            ParagraphTable.document_id == claim.document_id,
            ParagraphTable.doc_version != build_version,
        )
        .execution_options(synchronize_session=False)
    )
    await set_document_vectors_enabled(
        session, document_id=claim.document_id, doc_version=build_version, enabled=enabled
    )
    # 本次构建进入就绪的时间（knowledge-admin-v2.md 第 2.2 节），也是向量化阶段的结束时间
    ready_at = utcnow()
    if not await complete_document(session, claim, active_version=build_version, ready_at=ready_at):
        return FinalizeOutcome.LOST
    return FinalizeOutcome.READY


async def finalize(ctx: KnowledgeWorkerContext, claim: StageClaim) -> FinalizeOutcome:
    async with ctx.session_factory() as session:
        outcome = await finalize_document(session, claim)
        if outcome is FinalizeOutcome.READY:
            await session.commit()
    if outcome is FinalizeOutcome.READY:
        logger.info("文档 %s 入库完成", claim.document_id)
        await refresh_kb_counts(ctx.session_factory, [claim.kb_id])
    return outcome
