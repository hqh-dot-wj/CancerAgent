"""向量写入、缺失查询、批量删除（docs/design/knowledge-v1.md 第 7 节）。

加锁顺序（防死锁）：写向量先锁知识库（共享）再按 id 顺序锁文档（共享）；
知识库级变更只锁知识库（排他），文档级变更只锁文档（排他）。
SQL 一律走父表 kb_chunk_vector 加 space_id 条件，由分区裁剪落到具体分区。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from sqlalchemy import CursorResult, exists, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge.enums import DocumentStatus
from app.knowledge.spaces.write_set import lock_write_set
from app.knowledge.tables import ChunkTable, ChunkVectorTable, DocumentTable, ParagraphTable
from app.knowledge.text.embed_text import embed_text
from app.knowledge.vectors.layout import SpaceLayout
from app.knowledge.vectors.literals import vector_literal

__all__ = [
    "ChunkToEmbed",
    "delete_space_vectors",
    "missing_chunks",
    "set_document_vectors_enabled",
    "set_paragraph_vectors_enabled",
    "write_vectors",
]


@dataclass(frozen=True, slots=True)
class ChunkToEmbed:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    content_sha: str
    text: str  # embed_text(title_path, content) 的结果，直接送去向量化


async def missing_chunks(
    session: AsyncSession,
    *,
    kb_id: uuid.UUID,
    space_id: int,
    document_id: uuid.UUID | None = None,
    doc_version: int | None = None,
    after_id: uuid.UUID | None = None,
    serving_only: bool = False,
    limit: int,
) -> list[ChunkToEmbed]:
    """在这个空间里缺向量（没有同 chunk_id 且同 content_sha 的行）的分块，按 id 升序。

    serving_only：只看「在服务」的分块，即文档不在删除中、分块属于文档当前的 active_version
    （停用的也算：重新启用只翻标志，不该再补向量）。换模型的回填和完整性校验用它：首次入库
    就失败的文档没有可服务的版本，它的分块不该挡住切换；入库中的新版本由写集合保证写进目标空间。
    条件按需拼接，不写「参数 IS NULL OR …」：预编译后的通用计划用不上按文档的索引。
    """
    chunk, vec = ChunkTable, ChunkVectorTable
    has_vector = exists().where(
        vec.space_id == space_id,
        vec.chunk_id == chunk.id,
        vec.content_sha == chunk.content_sha,
    )
    stmt = (
        select(
            chunk.id,
            chunk.document_id,
            chunk.content_sha,
            chunk.content,
            ParagraphTable.title_path,
        )
        .join(ParagraphTable, ParagraphTable.id == chunk.paragraph_id)
        .where(chunk.kb_id == kb_id, ~has_vector)
    )
    if document_id is not None:
        stmt = stmt.where(chunk.document_id == document_id)
    if doc_version is not None:
        stmt = stmt.where(chunk.doc_version == doc_version)
    if after_id is not None:
        stmt = stmt.where(chunk.id > after_id)
    if serving_only:
        doc = DocumentTable
        stmt = stmt.join(doc, doc.id == chunk.document_id).where(
            doc.status != DocumentStatus.DELETING.value,
            chunk.doc_version == doc.active_version,
        )
    rows = (await session.execute(stmt.order_by(chunk.id).limit(limit))).all()
    return [
        ChunkToEmbed(
            chunk_id=row.id,
            document_id=row.document_id,
            content_sha=row.content_sha,
            text=embed_text(row.title_path or (), row.content),
        )
        for row in rows
    ]


_UPSERT_SQL = """
INSERT INTO kb_chunk_vector
  (chunk_id, space_id, kb_id, document_id, enabled, content_sha, embedding)
SELECT c.id, :space_id, c.kb_id, c.document_id, c.enabled, c.content_sha, CAST(v.emb AS vector)
FROM unnest(CAST(:ids AS uuid[]), CAST(:shas AS text[]), CAST(:embs AS text[])) AS v(id, sha, emb)
JOIN kb_chunk c ON c.id = v.id AND c.content_sha = v.sha AND c.kb_id = :kb_id
ON CONFLICT (chunk_id, space_id) DO UPDATE
  SET embedding = EXCLUDED.embedding,
      content_sha = EXCLUDED.content_sha,
      enabled = EXCLUDED.enabled
"""

_LOCK_DOCUMENTS_SQL = """
SELECT id FROM kb_document WHERE id = ANY(CAST(:ids AS uuid[])) ORDER BY id FOR SHARE
"""


async def write_vectors(
    session: AsyncSession,
    *,
    kb_id: uuid.UUID,
    layout: SpaceLayout,
    items: Sequence[tuple[ChunkToEmbed, Sequence[float]]],
) -> int:
    """写入一批向量，返回写入（含覆盖）的行数。

    空间已经不在写集合里时什么都不写，返回 0。分块已删除或 content_sha 变了的条目跳过：
    它们会由新版本的分块重新向量化。调用方负责提交。
    """
    if not items:
        return 0
    for _, vector in items:
        if len(vector) != layout.dims:
            raise ValueError(f"向量维度 {len(vector)} 与空间维度 {layout.dims} 不一致")
    write_set = await lock_write_set(session, kb_id, mode="share")
    if write_set is None or layout.space_id not in write_set:
        return 0
    document_ids = sorted({chunk.document_id for chunk, _ in items})
    await session.execute(text(_LOCK_DOCUMENTS_SQL), {"ids": document_ids})
    params = {
        "kb_id": kb_id,
        "space_id": layout.space_id,
        "ids": [chunk.chunk_id for chunk, _ in items],
        "shas": [chunk.content_sha for chunk, _ in items],
        "embs": [vector_literal(vector) for _, vector in items],
    }
    result = cast(CursorResult[object], await session.execute(text(_UPSERT_SQL), params))
    return result.rowcount


_DELETE_SPACE_SQL = """
DELETE FROM kb_chunk_vector
WHERE space_id = :space_id AND chunk_id IN (
  SELECT chunk_id FROM kb_chunk_vector
  WHERE space_id = :space_id AND kb_id = :kb_id
  LIMIT :limit
)
"""


async def delete_space_vectors(
    session: AsyncSession,
    *,
    kb_id: uuid.UUID,
    space_id: int,
    limit: int,
) -> int:
    """删这个库在这个空间里的一批向量，返回删除的行数；返回 0 表示删完了。

    空间还在写集合里时拒绝删除、返回 0：服务空间和迁移中的空间不能被误删。
    """
    write_set = await lock_write_set(session, kb_id, mode="share")
    if write_set is not None and space_id in write_set:
        return 0
    params = {"kb_id": kb_id, "space_id": space_id, "limit": limit}
    result = cast(CursorResult[object], await session.execute(text(_DELETE_SPACE_SQL), params))
    return result.rowcount


_DISABLE_CHUNKS_SQL = """
UPDATE kb_chunk SET enabled = false
WHERE document_id = :document_id AND doc_version = :doc_version AND enabled
"""

_ENABLE_CHUNKS_SQL = """
UPDATE kb_chunk AS c SET enabled = true
FROM kb_paragraph AS p
WHERE c.paragraph_id = p.id
  AND c.document_id = :document_id AND c.doc_version = :doc_version
  AND p.enabled AND NOT c.enabled
"""

_DISABLE_VECTORS_SQL = """
UPDATE kb_chunk_vector SET enabled = false
WHERE enabled AND chunk_id IN (
  SELECT id FROM kb_chunk WHERE document_id = :document_id AND doc_version = :doc_version
)
"""

_ENABLE_VECTORS_SQL = """
UPDATE kb_chunk_vector SET enabled = true
WHERE NOT enabled AND chunk_id IN (
  SELECT c.id FROM kb_chunk AS c
  JOIN kb_paragraph AS p ON p.id = c.paragraph_id
  WHERE c.document_id = :document_id AND c.doc_version = :doc_version AND p.enabled
)
"""

_PARAGRAPH_CHUNKS_ENABLE_SQL = """
UPDATE kb_chunk SET enabled = :enabled
WHERE paragraph_id = :paragraph_id AND enabled <> :enabled
"""

_PARAGRAPH_VECTORS_ENABLE_SQL = """
UPDATE kb_chunk_vector SET enabled = :enabled
WHERE enabled <> :enabled AND chunk_id IN (
  SELECT id FROM kb_chunk WHERE paragraph_id = :paragraph_id
)
"""


async def set_document_vectors_enabled(
    session: AsyncSession,
    *,
    document_id: uuid.UUID,
    doc_version: int,
    enabled: bool,
) -> None:
    """把这个文档某个版本的分块，以及它们在所有空间里的向量，按文档与段落的启停状态更新。

    调用方应已锁住文档行（FOR UPDATE）：收尾、启用、停用都是文档级变更。
    启用文档时，被单独停用的段落（p.enabled = false）仍保持停用。
    """
    params = {"document_id": document_id, "doc_version": doc_version}
    chunks_sql = _ENABLE_CHUNKS_SQL if enabled else _DISABLE_CHUNKS_SQL
    vectors_sql = _ENABLE_VECTORS_SQL if enabled else _DISABLE_VECTORS_SQL
    await session.execute(text(chunks_sql), params)
    await session.execute(text(vectors_sql), params)


async def set_paragraph_vectors_enabled(
    session: AsyncSession,
    *,
    paragraph_id: uuid.UUID,
    enabled: bool,
) -> None:
    """把单个段落下的分块及其在所有向量空间中的向量一起改成 enabled。"""
    params = {"paragraph_id": paragraph_id, "enabled": enabled}
    await session.execute(text(_PARAGRAPH_CHUNKS_ENABLE_SQL), params)
    await session.execute(text(_PARAGRAPH_VECTORS_ENABLE_SQL), params)
