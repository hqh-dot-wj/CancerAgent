"""前后邻段上下文窗口补全（docs/design/knowledge-v2.md 第 0、2.4 节）。

当 neighbor_window > 0 时，用一条批量 SQL 查出所有命中段落同文档、同版本、同顶层章节下
紧邻的前后已启用段落，不改变命中段落自身的 content 与 content_sha（评测零影响）。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence

from sqlalchemy import Integer, literal, select, tuple_
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge.retrieval.details import ChunkDetail
from app.knowledge.tables import ParagraphTable

__all__ = ["NeighborContext", "fetch_neighbors"]


class NeighborContext:
    __slots__ = ("after", "before")

    def __init__(self, before: tuple[str, ...] = (), after: tuple[str, ...] = ()) -> None:
        self.before = before
        self.after = after


def _same_section(anchor_titles: tuple[str, ...], neighbor_titles: Sequence[str]) -> bool:
    """同顶层章节（或任一方无章节标题）时才拼接，避免跨大章混入无关主题。"""
    if not anchor_titles or not neighbor_titles:
        return True
    return anchor_titles[0] == neighbor_titles[0]


async def fetch_neighbors(
    session: AsyncSession,
    anchors: Sequence[ChunkDetail],
    *,
    window: int,
) -> dict[uuid.UUID, NeighborContext]:
    """返回 {paragraph_id: NeighborContext}；window <= 0 或无锚点时零 SQL 返回空字典。"""
    if window <= 0 or not anchors:
        return {}
    wanted_keys: set[tuple[uuid.UUID, int, int]] = set()
    for anchor in anchors:
        for delta in range(-window, window + 1):
            if delta == 0:
                continue
            pos = anchor.paragraph_position + delta
            if pos >= 0:
                wanted_keys.add((anchor.document_id, anchor.doc_version, pos))
    if not wanted_keys:
        return {}
    para = ParagraphTable
    tuples = [
        tuple_(
            literal(doc_id, UUID(as_uuid=True)),
            literal(ver, Integer),
            literal(pos, Integer),
        )
        for doc_id, ver, pos in wanted_keys
    ]
    stmt = select(
        para.document_id,
        para.doc_version,
        para.position,
        para.title_path,
        para.content,
    ).where(para.enabled, tuple_(para.document_id, para.doc_version, para.position).in_(tuples))
    rows = (await session.execute(stmt)).all()
    by_key: Mapping[tuple[uuid.UUID, int, int], tuple[list[str], str]] = {
        (row.document_id, row.doc_version, row.position): (list(row.title_path or ()), row.content)
        for row in rows
    }
    return _assemble_contexts(anchors, by_key, window=window)


def _assemble_contexts(
    anchors: Sequence[ChunkDetail],
    by_key: Mapping[tuple[uuid.UUID, int, int], tuple[list[str], str]],
    *,
    window: int,
) -> dict[uuid.UUID, NeighborContext]:
    out: dict[uuid.UUID, NeighborContext] = {}
    for anchor in anchors:
        before: list[str] = []
        after: list[str] = []
        for offset in range(window, 0, -1):
            hit = by_key.get(
                (anchor.document_id, anchor.doc_version, anchor.paragraph_position - offset)
            )
            if hit is not None and _same_section(anchor.title_path, hit[0]):
                before.append(hit[1])
        for offset in range(1, window + 1):
            hit = by_key.get(
                (anchor.document_id, anchor.doc_version, anchor.paragraph_position + offset)
            )
            if hit is not None and _same_section(anchor.title_path, hit[0]):
                after.append(hit[1])
        if before or after:
            out[anchor.paragraph_id] = NeighborContext(tuple(before), tuple(after))
    return out
