"""入库流水线测试的公共件（真实 PostgreSQL + 替身）。

- IngestHarness：worker 上下文和它用的替身（模型中心、对象存储、队列）放在一起，
  测试直接 await 阶段函数；
- seed_upload：造一个已上传、待解析的文档（原文件放进替身存储）；
- load_* / count_*：每次新开会话读库，看到的是已提交的状态；
- age_rows：把行的时间戳改到过去，模拟「很久没动」。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.storage import parsed_blocks_key
from app.knowledge.enums import DocumentStage, DocumentStatus
from app.knowledge.ingest.chunk_stage import run_chunk_stage
from app.knowledge.ingest.embedding import run_embed_stage
from app.knowledge.ingest.parse_stage import run_parse_stage
from app.knowledge.ingest.parsing import Block, BlockKind, ParsedDocument, dump_blocks
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.tables import (
    ChunkTable,
    ChunkVectorTable,
    DocumentTable,
    KnowledgeBaseTable,
    ParagraphTable,
)
from tests.helpers.knowledge_fakes import FakeModelHub, FakeObjectStorage, RecordingTaskQueue
from tests.helpers.knowledge_seed import seed_document, seed_kb

type Factory = async_sessionmaker[AsyncSession]

DIMS = 8
OCR_ROUTE = "ocr-route"


@dataclass
class IngestHarness:
    ctx: KnowledgeWorkerContext
    hub: FakeModelHub
    storage: FakeObjectStorage
    queue: RecordingTaskQueue

    @property
    def factory(self) -> Factory:
        return self.ctx.session_factory


def make_harness(
    settings: Settings, factory: Factory, *, hub: FakeModelHub | None = None
) -> IngestHarness:
    """默认两个空间：1（服务空间）和 2（换模型的目标），维度都是 DIMS。"""
    if hub is None:
        hub = FakeModelHub()
        hub.add_space(1, dims=DIMS)
        hub.add_space(2, dims=DIMS, model_id="embed-new")
    model_hub = hub
    storage = FakeObjectStorage()
    queue = RecordingTaskQueue()
    ctx = KnowledgeWorkerContext(
        settings=settings,
        session_factory=factory,
        storage=storage,
        queue=queue,
        model_hub_factory=lambda _session: model_hub,
    )
    return IngestHarness(ctx, model_hub, storage, queue)


async def create_kb(harness: IngestHarness, **fields: Any) -> uuid.UUID:
    async with harness.factory() as session:
        kb = await seed_kb(session, **fields)
        await session.commit()
        return kb.id


async def seed_upload(
    harness: IngestHarness,
    data: bytes,
    *,
    kb_id: uuid.UUID | None = None,
    name: str = "手册.txt",
    stage: DocumentStage = DocumentStage.PARSE,
    upload: bool = True,
    **fields: Any,
) -> tuple[uuid.UUID, uuid.UUID]:
    """待解析的文档：processing、从没就绪过（active_version=0），原文件已经直传到存储。"""
    if kb_id is None:
        kb_id = await create_kb(harness)
    async with harness.factory() as session:
        kb = await session.get(KnowledgeBaseTable, kb_id)
        assert kb is not None
        document = await seed_document(
            session,
            kb,
            name=name,
            status=DocumentStatus.PROCESSING,
            active_version=0,
            data=data,
            stage=stage.value,
            **fields,
        )
        await session.commit()
    if upload:
        harness.storage.upload(document.storage_key, data)
    return kb_id, document.id


def store_blocks(harness: IngestHarness, document_id: uuid.UUID, paragraphs: Sequence[str]) -> None:
    """直接放一份 blocks.json，跳过解析：给分块阶段用。"""
    blocks = tuple(Block(BlockKind.PARAGRAPH, text) for text in paragraphs)
    raw = dump_blocks(ParsedDocument(blocks=blocks, page_count=None), {})
    harness.storage.upload(parsed_blocks_key(str(document_id)), raw, "application/json")


async def run_pipeline(harness: IngestHarness, document_id: uuid.UUID) -> None:
    """依次跑解析、分块、向量化；不调 OCR。"""
    await run_parse_stage(harness.ctx, document_id)
    await run_chunk_stage(harness.ctx, document_id)
    await run_embed_stage(harness.ctx, document_id)


async def load_document(factory: Factory, document_id: uuid.UUID) -> DocumentTable | None:
    async with factory() as session:
        return await session.get(DocumentTable, document_id)


async def load_kb(factory: Factory, kb_id: uuid.UUID) -> KnowledgeBaseTable | None:
    async with factory() as session:
        return await session.get(KnowledgeBaseTable, kb_id)


async def load_paragraphs(factory: Factory, document_id: uuid.UUID) -> list[ParagraphTable]:
    stmt = (
        select(ParagraphTable)
        .where(ParagraphTable.document_id == document_id)
        .order_by(ParagraphTable.doc_version, ParagraphTable.position)
    )
    async with factory() as session:
        return list((await session.execute(stmt)).scalars().all())


async def load_chunks(factory: Factory, document_id: uuid.UUID) -> list[ChunkTable]:
    stmt = (
        select(ChunkTable)
        .where(ChunkTable.document_id == document_id)
        .order_by(ChunkTable.doc_version, ChunkTable.position)
    )
    async with factory() as session:
        return list((await session.execute(stmt)).scalars().all())


async def count_vectors(factory: Factory, document_id: uuid.UUID) -> dict[int, int]:
    """每个空间里这个文档的向量行数。"""
    stmt = (
        select(ChunkVectorTable.space_id, func.count())
        .where(ChunkVectorTable.document_id == document_id)
        .group_by(ChunkVectorTable.space_id)
    )
    async with factory() as session:
        rows = (await session.execute(stmt)).all()
    return {space_id: total for space_id, total in rows}


async def enabled_vectors(factory: Factory, document_id: uuid.UUID) -> set[bool]:
    stmt = select(ChunkVectorTable.enabled).where(ChunkVectorTable.document_id == document_id)
    async with factory() as session:
        return set((await session.execute(stmt)).scalars().all())


async def update_rows(
    factory: Factory,
    table: type[DocumentTable] | type[KnowledgeBaseTable],
    ids: Sequence[uuid.UUID],
    **values: Any,
) -> None:
    async with factory() as session:
        await session.execute(
            update(table)
            .where(table.id.in_(ids))
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        await session.commit()


async def age_rows(
    factory: Factory,
    table: type[DocumentTable] | type[KnowledgeBaseTable],
    ids: Sequence[uuid.UUID],
    *,
    minutes: float = 10,
    column: str = "updated_at",
) -> None:
    """把时间戳改到 minutes 分钟之前。"""
    await update_rows(factory, table, ids, **{column: func.now() - timedelta(minutes=minutes)})
