"""段落级分块构造与多空间向量化公共辅助（供 paragraphs_service 与 paragraph_questions 共用）。

- 调向量模型 API 时不持有任何数据库行锁；
- 写库时按全局防死锁顺序：先 lock_write_set(share) 锁知识库写集合，再 FOR UPDATE 锁文档行；
- 计量归属由调用方经 knowledge_attribution 构造（ingest_embed，带库和文档）。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils import sha256_hex, uuid7
from app.knowledge.documents_service import lock_document
from app.knowledge.enums import ChunkSourceType, DocumentStatus
from app.knowledge.errors import (
    document_state_conflict,
    embedding_space_not_found,
    paragraph_not_found,
    write_set_changed,
)
from app.knowledge.ports import ModelHubPort
from app.knowledge.schemas.common import ChunkPolicy
from app.knowledge.spaces.write_set import compute_write_set, lock_write_set
from app.knowledge.tables import ChunkTable, DocumentTable, KnowledgeBaseTable, ParagraphTable
from app.knowledge.text import (
    ANALYZER_VERSION,
    TermTrie,
    build_tsvector,
    embed_text,
    term_trie_for,
)
from app.knowledge.vectors import (
    ChunkToEmbed,
    SpaceLayout,
    ensure_space_partition,
    write_vectors,
)
from app.model_hub.domain import AttributionContext, EmbedInputKind, EmbedRequest

__all__ = [
    "ChunkBuildContext",
    "KbWriteSpec",
    "ParagraphTarget",
    "PreparedChunk",
    "SpaceEmbeddings",
    "embed_texts_for_spaces",
    "ensure_complete_embeddings",
    "find_serving_paragraph",
    "lock_ready_document_and_kb",
    "next_doc_positions",
    "paragraph_uuid",
    "prepare_chunk_rows",
    "read_kb_spec",
    "store_chunks_and_vectors",
]

logger = logging.getLogger(__name__)

_READY = DocumentStatus.READY.value


@dataclass(frozen=True, slots=True)
class ParagraphTarget:
    """定位知识库下的某个文档段落。"""

    document_id: str
    paragraph_id: str


@dataclass(frozen=True, slots=True)
class KbWriteSpec:
    kb_id: uuid.UUID
    write_set: tuple[int, ...]
    term_version: int
    policy: ChunkPolicy
    terms: TermTrie


@dataclass(frozen=True, slots=True)
class ChunkBuildContext:
    kb_id: uuid.UUID
    document_id: uuid.UUID
    paragraph_id: uuid.UUID
    doc_version: int
    start_position: int
    enabled: bool


@dataclass(frozen=True, slots=True)
class PreparedChunk:
    row: dict[str, Any]
    embed_input: str


@dataclass(frozen=True, slots=True)
class SpaceEmbeddings:
    layout: SpaceLayout
    vectors: tuple[tuple[float, ...], ...]


def paragraph_uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise paragraph_not_found() from None


def _parse_policy(raw: Mapping[str, Any] | None) -> ChunkPolicy:
    try:
        return ChunkPolicy.model_validate(raw or {})
    except ValidationError:
        return ChunkPolicy.model_validate({})


async def read_kb_spec(session: AsyncSession, kb_id: uuid.UUID) -> KbWriteSpec:
    """无锁读取知识库当前写集合、分块策略与术语前缀树，供调向量网关前准备文本。"""
    kb = KnowledgeBaseTable
    stmt = select(
        kb.space_id, kb.pending_space_id, kb.previous_space_id, kb.term_version, kb.chunk_policy
    ).where(kb.id == kb_id)
    row = (await session.execute(stmt)).one()
    write_set = compute_write_set(row.space_id, row.pending_space_id, row.previous_space_id)
    terms = await term_trie_for(session, {kb_id: row.term_version})
    return KbWriteSpec(
        kb_id=kb_id,
        write_set=write_set,
        term_version=row.term_version,
        policy=_parse_policy(row.chunk_policy),
        terms=terms,
    )


async def embed_texts_for_spaces(
    session: AsyncSession,
    model_hub: ModelHubPort,
    *,
    space_ids: Sequence[int],
    texts: Sequence[str],
    attribution: AttributionContext,
) -> dict[int, SpaceEmbeddings]:
    """确保各空间分区就绪后，并发调用向量模型网关（调用期间不持有业务行锁）。"""
    if not texts or not space_ids:
        return {}
    layouts: list[SpaceLayout] = []
    for space_id in space_ids:
        space = await model_hub.get_embedding_space(space_id)
        if space is None:
            raise embedding_space_not_found(space_id)
        layouts.append(SpaceLayout.from_space(space))
    await asyncio.gather(*(ensure_space_partition(session, layout) for layout in layouts))
    await session.commit()
    responses = await asyncio.gather(
        *(
            model_hub.embed(
                EmbedRequest(
                    space_id=layout.space_id,
                    texts=tuple(texts),
                    input_kind=EmbedInputKind.DOCUMENT,
                    attribution=attribution,
                )
            )
            for layout in layouts
        )
    )
    return {
        layout.space_id: SpaceEmbeddings(layout=layout, vectors=resp.vectors)
        for layout, resp in zip(layouts, responses, strict=True)
    }


async def ensure_complete_embeddings(
    session: AsyncSession,
    model_hub: ModelHubPort,
    *,
    texts: Sequence[str],
    attribution: AttributionContext,
    existing: dict[int, SpaceEmbeddings],
    write_set: Sequence[int],
) -> dict[int, SpaceEmbeddings]:
    """若加锁后发现写集合刚新增了迁移目标空间，补算缺失空间的向量。"""
    missing = [sid for sid in write_set if sid not in existing]
    if not missing or not texts:
        return existing
    added = await embed_texts_for_spaces(
        session, model_hub, space_ids=missing, texts=texts, attribution=attribution
    )
    return {**existing, **added}


async def lock_ready_document_and_kb(
    session: AsyncSession, kb_id: uuid.UUID, document_id: str
) -> tuple[tuple[int, ...], DocumentTable]:
    """按全局防死锁顺序加锁：先共享锁知识库读最新写集合，再排他锁文档并校验为 ready。"""
    write_set = await lock_write_set(session, kb_id, mode="share")
    doc = await lock_document(session, kb_id, document_id)
    if write_set is None or doc.status != _READY or doc.active_version <= 0:
        raise document_state_conflict("只有已就绪的文档支持在线编辑段落或关联问题")
    return write_set, doc


async def find_serving_paragraph(
    session: AsyncSession, doc: DocumentTable, raw_paragraph_id: str
) -> ParagraphTable:
    stmt = select(ParagraphTable).where(
        ParagraphTable.id == paragraph_uuid(raw_paragraph_id),
        ParagraphTable.document_id == doc.id,
        ParagraphTable.doc_version == doc.active_version,
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise paragraph_not_found()
    return row


async def next_doc_positions(
    session: AsyncSession, document_id: uuid.UUID, doc_version: int
) -> tuple[int, int]:
    p_max = select(func.coalesce(func.max(ParagraphTable.position) + 1, 0)).where(
        ParagraphTable.document_id == document_id, ParagraphTable.doc_version == doc_version
    )
    c_max = select(func.coalesce(func.max(ChunkTable.position) + 1, 0)).where(
        ChunkTable.document_id == document_id, ChunkTable.doc_version == doc_version
    )
    row = (await session.execute(select(p_max.scalar_subquery(), c_max.scalar_subquery()))).one()
    return int(row[0]), int(row[1])


def prepare_chunk_rows(
    build_ctx: ChunkBuildContext,
    *,
    title_path: Sequence[str],
    items: Sequence[tuple[str, ChunkSourceType]],
    spec: KbWriteSpec,
) -> list[PreparedChunk]:
    """构建待入库的 kb_chunk 字典及对应的向量化文本。"""
    prepared: list[PreparedChunk] = []
    for offset, (content, kind) in enumerate(items):
        text_for_embed = embed_text(title_path, content)
        row = {
            "id": uuid7(),
            "kb_id": build_ctx.kb_id,
            "document_id": build_ctx.document_id,
            "paragraph_id": build_ctx.paragraph_id,
            "doc_version": build_ctx.doc_version,
            "position": build_ctx.start_position + offset,
            "source_type": kind.value,
            "content": content,
            "content_sha": sha256_hex(text_for_embed),
            "tsv": build_tsvector(title_path, content, spec.terms),
            "analyzer_version": ANALYZER_VERSION,
            "term_version": spec.term_version,
            "enabled": build_ctx.enabled,
        }
        prepared.append(PreparedChunk(row=row, embed_input=text_for_embed))
    return prepared


async def store_chunks_and_vectors(
    session: AsyncSession,
    *,
    kb_id: uuid.UUID,
    prepared: Sequence[PreparedChunk],
    embeddings: Mapping[int, SpaceEmbeddings],
    write_set: Sequence[int],
) -> None:
    """批量插入 kb_chunk 并写入写集合所有向量空间的向量。

    只补算过一次缺的空间：第二次加锁前写集合又变了（并发发起换模型，概率很低），
    这里还会缺空间，记一条日志并报 409 WRITE_SET_CHANGED，让调用方重试，不改算法。
    """
    if not prepared:
        return
    missing = [sid for sid in write_set if sid not in embeddings]
    if missing:
        logger.warning("知识库 %s 的写集合在补算向量后又变了，缺空间 %s", kb_id, missing)
        raise write_set_changed()
    await session.execute(insert(ChunkTable), [item.row for item in prepared])
    chunks = [
        ChunkToEmbed(
            chunk_id=item.row["id"],
            document_id=item.row["document_id"],
            content_sha=item.row["content_sha"],
            text=item.embed_input,
        )
        for item in prepared
    ]
    for space_id in write_set:
        pack = embeddings[space_id]
        pairs = list(zip(chunks, pack.vectors, strict=True))
        await write_vectors(session, kb_id=kb_id, layout=pack.layout, items=pairs)
