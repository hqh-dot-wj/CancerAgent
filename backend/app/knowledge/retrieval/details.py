"""检索第 6 步：一次查询取出候选分块的正文、所在段落和文档名（设计第 8.2 节）。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge.tables import ChunkTable, DocumentTable, ParagraphTable

__all__ = ["ChunkDetail", "fetch_details"]


@dataclass(frozen=True, slots=True)
class ChunkDetail:
    """chunk_content 用来拼重排的文档文本，paragraph_content 是返回给调用方的正文。

    paragraph_sha 是段落的 content_sha，评测按它判定命中，不用再查库。
    """

    chunk_id: uuid.UUID
    paragraph_id: uuid.UUID
    kb_id: uuid.UUID
    document_id: uuid.UUID
    document_name: str
    chunk_content: str
    title_path: tuple[str, ...]
    paragraph_content: str
    paragraph_sha: str
    page_start: int | None
    page_end: int | None
    token_count: int
    doc_version: int = 1
    paragraph_position: int = 0
    source_type: int = 0


async def fetch_details(
    session: AsyncSession, chunk_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, ChunkDetail]:
    """取不到的分块（两条语句之间被并发删掉）不在结果里，调用方跳过它们。"""
    if not chunk_ids:
        return {}
    chunk, paragraph, document = ChunkTable, ParagraphTable, DocumentTable
    stmt = (
        select(
            chunk.id,
            chunk.paragraph_id,
            chunk.kb_id,
            chunk.document_id,
            chunk.content.label("chunk_content"),
            paragraph.title_path,
            paragraph.content.label("paragraph_content"),
            paragraph.content_sha.label("paragraph_sha"),
            paragraph.page_start,
            paragraph.page_end,
            paragraph.token_count,
            paragraph.doc_version,
            paragraph.position.label("paragraph_position"),
            chunk.source_type,
            document.name.label("document_name"),
        )
        .join(paragraph, paragraph.id == chunk.paragraph_id)
        .join(document, document.id == chunk.document_id)
        .where(chunk.id.in_(list(chunk_ids)))
    )
    result = await session.execute(stmt)
    return {
        row.id: ChunkDetail(
            chunk_id=row.id,
            paragraph_id=row.paragraph_id,
            kb_id=row.kb_id,
            document_id=row.document_id,
            document_name=row.document_name,
            chunk_content=row.chunk_content,
            title_path=tuple(row.title_path or ()),
            paragraph_content=row.paragraph_content,
            paragraph_sha=row.paragraph_sha,
            page_start=row.page_start,
            page_end=row.page_end,
            token_count=row.token_count,
            doc_version=row.doc_version,
            paragraph_position=row.paragraph_position,
            source_type=row.source_type,
        )
        for row in result.all()
    }
