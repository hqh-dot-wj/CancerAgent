"""写集合：写向量的地方都要写满的空间列表（docs/design/knowledge-v1.md 第 2.1、9 节）。

从迁移开始到旧空间退役，新旧两个空间都在写集合里，所以迁移期间新入库的文档两边都会写。
"""

from __future__ import annotations

import uuid
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge.tables import KnowledgeBaseTable

__all__ = ["compute_write_set", "lock_write_set"]


def compute_write_set(
    space_id: int,
    pending_space_id: int | None,
    previous_space_id: int | None,
) -> tuple[int, ...]:
    """服务空间、迁移目标、保留期空间中的非空值，按这个顺序。"""
    ordered = (space_id, pending_space_id, previous_space_id)
    return tuple(dict.fromkeys(value for value in ordered if value is not None))


async def lock_write_set(
    session: AsyncSession,
    kb_id: uuid.UUID,
    *,
    mode: Literal["share", "update"] = "share",
) -> tuple[int, ...] | None:
    """锁住知识库行并读出写集合；库不存在时返回 None。

    写向量用 share：和迁移的开始、切换、取消、退役（update）互斥，彼此之间不互斥。
    """
    stmt = (
        select(
            KnowledgeBaseTable.space_id,
            KnowledgeBaseTable.pending_space_id,
            KnowledgeBaseTable.previous_space_id,
        )
        .where(KnowledgeBaseTable.id == kb_id)
        .with_for_update(read=mode == "share")
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return None
    return compute_write_set(row.space_id, row.pending_space_id, row.previous_space_id)
