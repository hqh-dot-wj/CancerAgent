"""知识库行上的统计列 chunk_count、document_count（docs/design/knowledge-v1.md 第 2.1、6.3 节）。

接口（上传、启停、删除文档）和 worker（收尾、清理、巡检）共用。统计要单独成事务、
在文档级事务提交之后做：同一事务里先锁文档再锁知识库，会和先锁知识库的写向量事务死锁。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

__all__ = ["refresh_kb_counts", "refresh_kb_counts_after_commit", "refresh_kb_counts_in"]

_REFRESH_COUNTS_SQL = """
UPDATE knowledge_base AS kb
SET chunk_count = (SELECT count(*) FROM kb_chunk AS c WHERE c.kb_id = kb.id AND c.enabled),
    document_count = (
      SELECT count(*) FROM kb_document AS d WHERE d.kb_id = kb.id AND d.status <> 'deleting'
    )
WHERE kb.id = ANY(CAST(:ids AS uuid[])) AND kb.status = 'active'
"""


async def refresh_kb_counts_in(session: AsyncSession, kb_ids: Sequence[uuid.UUID]) -> None:
    """重新统计已启用的分块数、未删除的文档数。只是统计：不改 version、updated_at。"""
    unique = sorted(set(kb_ids))
    if unique:
        await session.execute(text(_REFRESH_COUNTS_SQL), {"ids": unique})


async def refresh_kb_counts(
    factory: async_sessionmaker[AsyncSession], kb_ids: Sequence[uuid.UUID]
) -> None:
    """独立的短事务：只锁知识库行，和文档级事务之间没有锁顺序问题。"""
    async with factory() as session:
        await refresh_kb_counts_in(session, kb_ids)
        await session.commit()


async def refresh_kb_counts_after_commit(session: AsyncSession, kb_id: uuid.UUID) -> None:
    """接口用：先提交请求事务（放掉文档锁），再在同一会话上用新事务刷新统计并提交。"""
    await session.commit()
    await refresh_kb_counts_in(session, [kb_id])
    await session.commit()
