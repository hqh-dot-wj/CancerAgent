"""知识库测试数据：直接写表造知识库、文档、段落、分块和向量（不经过入库流水线）。

分块的 tsv、content_sha 用和生产相同的函数生成；向量用 FakeModelHub 的确定性向量。
调用方负责提交。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.storage import raw_document_key
from app.core.utils import sha256_hex
from app.knowledge.enums import DocumentStatus, KnowledgeBaseStatus
from app.knowledge.tables import ChunkTable, DocumentTable, KnowledgeBaseTable, ParagraphTable
from app.knowledge.text import (
    ANALYZER_VERSION,
    EMPTY_TRIE,
    TermTrie,
    build_tsvector,
    embed_text,
    paragraph_sha,
)
from app.knowledge.vectors import SpaceLayout, ensure_space_partition, missing_chunks, write_vectors
from tests.helpers.knowledge_fakes import FakeModelHub

SEED_OWNER_ID = "u_seed_owner"
_SEED_BATCH = 10_000


async def seed_kb(
    session: AsyncSession,
    *,
    owner_id: str = SEED_OWNER_ID,
    name: str = "产品手册",
    space_id: int = 1,
    **fields: Any,
) -> KnowledgeBaseTable:
    """fields 可以覆盖任意列，如 pending_space_id、status、chunk_policy。"""
    defaults: dict[str, Any] = {
        "status": KnowledgeBaseStatus.ACTIVE.value,
        "chunk_policy": {},
        "retrieval_defaults": {},
    }
    kb = KnowledgeBaseTable(name=name, owner_id=owner_id, space_id=space_id, **(defaults | fields))
    session.add(kb)
    await session.flush()
    return kb


async def seed_document(
    session: AsyncSession,
    kb: KnowledgeBaseTable,
    *,
    name: str = "手册.txt",
    status: DocumentStatus = DocumentStatus.READY,
    active_version: int | None = 1,
    enabled: bool = True,
    data: bytes | None = None,
    **fields: Any,
) -> DocumentTable:
    """data 只用来算 sha256 和大小（不写对象存储）；不给时每个文档用随机内容，不会撞去重索引。"""
    document_id = uuid.uuid4()
    content = data if data is not None else uuid.uuid4().bytes
    document = DocumentTable(
        id=document_id,
        kb_id=kb.id,
        name=name,
        mime_type="text/plain",
        size_bytes=len(content),
        sha256=sha256_hex(content),
        storage_key=raw_document_key(str(kb.id), str(document_id), name),
        status=status.value,
        enabled=enabled,
        active_version=active_version,
        parse_report={},
        uploaded_by=kb.owner_id,
        **fields,
    )
    session.add(document)
    await session.flush()
    return document


async def seed_chunks(
    session: AsyncSession,
    document: DocumentTable,
    contents: Sequence[str],
    *,
    title_path: Sequence[str] = ("手册",),
    doc_version: int | None = None,
    enabled: bool | None = None,
    terms: TermTrie = EMPTY_TRIE,
) -> list[ChunkTable]:
    """每条内容一个段落、一个分块。enabled 默认取「文档已就绪且启用」。"""
    version = doc_version if doc_version is not None else document.active_version
    is_enabled = (
        enabled
        if enabled is not None
        else document.enabled and document.status == DocumentStatus.READY.value
    )
    paragraphs = [
        ParagraphTable(
            id=uuid.uuid4(),
            kb_id=document.kb_id,
            document_id=document.id,
            doc_version=version,
            position=position,
            title_path=list(title_path),
            content=content,
            content_sha=paragraph_sha(content),
            token_count=len(content),
        )
        for position, content in enumerate(contents)
    ]
    chunks = [
        ChunkTable(
            id=uuid.uuid4(),
            kb_id=document.kb_id,
            document_id=document.id,
            paragraph_id=paragraph.id,
            doc_version=version,
            position=paragraph.position,
            source_type=0,
            content=paragraph.content,
            content_sha=sha256_hex(embed_text(title_path, paragraph.content)),
            tsv=build_tsvector(title_path, paragraph.content, terms),
            analyzer_version=ANALYZER_VERSION,
            term_version=0,
            enabled=is_enabled,
        )
        for paragraph in paragraphs
    ]
    session.add_all(paragraphs)
    await session.flush()
    session.add_all(chunks)
    await session.flush()
    return chunks


async def seed_vectors(
    session: AsyncSession,
    *,
    kb_id: uuid.UUID,
    layout: SpaceLayout,
    hub: FakeModelHub,
) -> int:
    """给这个库在这个空间里缺向量的分块全部补上向量（分区不存在时先建），返回写入行数。"""
    await ensure_space_partition(session, layout)
    pending = await missing_chunks(
        session, kb_id=kb_id, space_id=layout.space_id, limit=_SEED_BATCH
    )
    items = [(chunk, hub.vector_for(layout.space_id, chunk.text)) for chunk in pending]
    return await write_vectors(session, kb_id=kb_id, layout=layout, items=items)
