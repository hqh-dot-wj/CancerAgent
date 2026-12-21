"""删除（docs/design/knowledge-v1.md 第 6.4 节）：purge_document、purge_knowledge_base。

都是先删数据、最后删行：行还在，巡检就能补投，中途崩溃不会留下没人管的数据。
- 文档：分批删分块（向量级联删除）→ 分批删段落 → 删对象存储前缀 → 删文档行。
- 知识库：先把它的文档都标成 deleting（阶段任务凭租约的写入随之失效），再按库分批删分块、段落，
  按页删文档的对象和行，最后在同一个事务里删 IAM 授权和知识库行（术语、评测用例、迁移级联删除）。
每批一个短事务；每次任务最多执行 PURGE_BATCHES_PER_RUN 批，做不完就重新投递自己。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Sequence
from typing import Any, cast

from sqlalchemy import ColumnElement, CursorResult, Delete, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.storage import document_prefixes
from app.iam.permissions import ResourceType
from app.iam.ports import GrantStore
from app.iam.repo import SqlAlchemyIamStore
from app.knowledge import task_names
from app.knowledge.counts import refresh_kb_counts
from app.knowledge.enums import DocumentStatus, KnowledgeBaseStatus
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.stages import TransientStageError, send_task
from app.knowledge.ports import ObjectStorage
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.tables import ChunkTable, DocumentTable, KnowledgeBaseTable, ParagraphTable

__all__ = [
    "PURGE_BATCHES_PER_RUN",
    "delete_document_objects",
    "purge_document",
    "purge_knowledge_base",
]

logger = logging.getLogger(__name__)

PURGE_BATCH = 1000  # 每条 DELETE 最多删的行数
PURGE_DOCUMENTS_PER_BATCH = 100  # 删知识库时每批处理的文档数（对象存储前缀 + 文档行）
PURGE_BATCHES_PER_RUN = 50
STORAGE_CONCURRENCY = 8

type GrantStoreFactory = Callable[[AsyncSession], GrantStore]
type _Factory = async_sessionmaker[AsyncSession]

_DELETING = DocumentStatus.DELETING.value


def sql_grant_store(session: AsyncSession) -> GrantStore:
    """生产用 IAM 的 SQL 存储：和删知识库行在同一个会话、同一个事务里。"""
    return SqlAlchemyIamStore(session)


class _Budget:
    """一次任务可以执行的满批数，几个删除步骤共用。

    只有删满一批才计数：删不满说明这一步已经做完，确认「已删空」不占额度，
    否则额度小的时候每次任务都花在确认前几步上，永远轮不到后面的步骤。
    """

    def __init__(self, batches: int) -> None:
        self.left = batches

    def has_room(self) -> bool:
        return self.left > 0

    def spend(self) -> None:
        self.left -= 1


def _batch_delete(
    table: type[ChunkTable] | type[ParagraphTable], condition: ColumnElement[bool]
) -> Delete:
    ids = select(table.id).where(condition).limit(PURGE_BATCH)
    return delete(table).where(table.id.in_(ids)).execution_options(synchronize_session=False)


async def _execute_batch(factory: _Factory, stmt: Delete) -> int:
    async with factory() as session:
        result = cast(CursorResult[Any], await session.execute(stmt))
        await session.commit()
    return result.rowcount


async def _drain(factory: _Factory, stmt: Delete, budget: _Budget) -> bool:
    """反复执行同一条批量 DELETE，直到删不满一批（删完，返回 True）或额度用完（返回 False）。"""
    while budget.has_room():
        if await _execute_batch(factory, stmt) < PURGE_BATCH:
            return True
        budget.spend()
    return False


async def delete_document_objects(
    storage: ObjectStorage, documents: Sequence[tuple[uuid.UUID, uuid.UUID]]
) -> None:
    """删这些文档 (kb_id, document_id) 在对象存储里的全部前缀；失败按存储暂时不可用，可重试。"""
    prefixes = [
        prefix
        for kb_id, document_id in documents
        for prefix in document_prefixes(str(kb_id), str(document_id))
    ]
    semaphore = asyncio.Semaphore(STORAGE_CONCURRENCY)

    async def remove(prefix: str) -> int:
        async with semaphore:
            return await storage.delete_prefix(prefix)

    results = await asyncio.gather(*(remove(prefix) for prefix in prefixes), return_exceptions=True)
    failure = next((item for item in results if isinstance(item, BaseException)), None)
    if failure is not None:
        logger.warning("删除文档对象失败", exc_info=failure)
        raise TransientStageError(
            DocumentErrorCode.STORAGE_ERROR, "对象存储暂时不可用"
        ) from failure


async def _delete_document_rows(
    factory: _Factory, document_ids: Sequence[uuid.UUID]
) -> list[uuid.UUID]:
    """删 deleting 状态的文档行（残留的段落、分块、向量级联删除），返回涉及的知识库。"""
    stmt = (
        delete(DocumentTable)
        .where(DocumentTable.id.in_(document_ids), DocumentTable.status == _DELETING)
        .returning(DocumentTable.kb_id)
        .execution_options(synchronize_session=False)
    )
    async with factory() as session:
        kb_ids = list((await session.execute(stmt)).scalars().all())
        await session.commit()
    return kb_ids


async def _touch_deleting_document(factory: _Factory, document_id: uuid.UUID) -> uuid.UUID | None:
    """确认文档在 deleting 并刷新 updated_at（巡检 2 分钟内不再补投），返回知识库 id。"""
    doc = DocumentTable
    stmt = (
        update(doc)
        .where(doc.id == document_id, doc.status == _DELETING)
        .values(updated_at=func.now())
        .returning(doc.kb_id)
        .execution_options(synchronize_session=False)
    )
    async with factory() as session:
        kb_id = (await session.execute(stmt)).scalar_one_or_none()
        await session.commit()
    return kb_id


async def purge_document(ctx: KnowledgeWorkerContext, document_id: uuid.UUID) -> bool:
    """清理一个 deleting 的文档，返回是否已经删完。文档不在或不是 deleting 时什么都不做。"""
    factory = ctx.session_factory
    kb_id = await _touch_deleting_document(factory, document_id)
    if kb_id is None:
        return True
    budget = _Budget(PURGE_BATCHES_PER_RUN)
    chunks = _batch_delete(ChunkTable, ChunkTable.document_id == document_id)
    paragraphs = _batch_delete(ParagraphTable, ParagraphTable.document_id == document_id)
    if not (await _drain(factory, chunks, budget) and await _drain(factory, paragraphs, budget)):
        await send_task(ctx.queue, task_names.PURGE_DOCUMENT, document_id)
        return False
    await delete_document_objects(ctx.storage, [(kb_id, document_id)])
    await _delete_document_rows(factory, [document_id])
    await refresh_kb_counts(factory, [kb_id])
    logger.info("文档 %s 已删除", document_id)
    return True


# ---------------------------------------------------------------- 删除知识库


async def _start_kb_purge(factory: _Factory, kb_id: uuid.UUID) -> bool:
    """确认知识库在 deleting，并把它的文档都标成 deleting。先锁知识库再锁文档，同第 7 节顺序。"""
    kb, doc = KnowledgeBaseTable, DocumentTable
    touch = (
        update(kb)
        .where(kb.id == kb_id, kb.status == KnowledgeBaseStatus.DELETING.value)
        .values(updated_at=func.now())
        .returning(kb.id)
        .execution_options(synchronize_session=False)
    )
    mark = (
        update(doc)
        .where(doc.kb_id == kb_id, doc.status != _DELETING)
        .values(status=_DELETING, updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    async with factory() as session:
        if (await session.execute(touch)).first() is None:
            return False
        await session.execute(mark)
        await session.commit()
    return True


async def _document_page(factory: _Factory, kb_id: uuid.UUID) -> list[tuple[uuid.UUID, uuid.UUID]]:
    doc = DocumentTable
    stmt = (
        select(doc.kb_id, doc.id)
        .where(doc.kb_id == kb_id, doc.status == _DELETING)
        .order_by(doc.id)
        .limit(PURGE_DOCUMENTS_PER_BATCH)
    )
    async with factory() as session:
        result = await session.execute(stmt)
    return [(owner, document_id) for owner, document_id in result.all()]


async def _drain_documents(ctx: KnowledgeWorkerContext, kb_id: uuid.UUID, budget: _Budget) -> bool:
    """按页删文档：先删这一页的对象，再删这一页的行（行是对象还没删完的标记）。"""
    while budget.has_room():
        documents = await _document_page(ctx.session_factory, kb_id)
        if documents:
            await delete_document_objects(ctx.storage, documents)
            await _delete_document_rows(
                ctx.session_factory, [document_id for _, document_id in documents]
            )
        if len(documents) < PURGE_DOCUMENTS_PER_BATCH:
            return True
        budget.spend()
    return False


async def _delete_kb_row(factory: _Factory, kb_id: uuid.UUID, grants: GrantStoreFactory) -> None:
    """IAM 授权和知识库行在同一个事务里删：不会留下指向已删除资源的授权。"""
    kb = KnowledgeBaseTable
    lock = (
        select(kb.id)
        .where(kb.id == kb_id, kb.status == KnowledgeBaseStatus.DELETING.value)
        .with_for_update()
    )
    async with factory() as session:
        if (await session.execute(lock)).first() is None:
            return
        removed = await grants(session).delete_resource_grants(
            ResourceType.KNOWLEDGE_BASE, str(kb_id)
        )
        await session.execute(
            delete(kb).where(kb.id == kb_id).execution_options(synchronize_session=False)
        )
        await session.commit()
    logger.info("知识库 %s 已删除，清理授权 %d 条", kb_id, removed)


async def purge_knowledge_base(
    ctx: KnowledgeWorkerContext,
    kb_id: uuid.UUID,
    *,
    grants: GrantStoreFactory = sql_grant_store,
) -> bool:
    """清理一个 deleting 的知识库，返回是否已经删完。知识库不在或不是 deleting 时什么都不做。"""
    factory = ctx.session_factory
    if not await _start_kb_purge(factory, kb_id):
        return True
    budget = _Budget(PURGE_BATCHES_PER_RUN)
    chunks = _batch_delete(ChunkTable, ChunkTable.kb_id == kb_id)
    paragraphs = _batch_delete(ParagraphTable, ParagraphTable.kb_id == kb_id)
    drained = (
        await _drain(factory, chunks, budget)
        and await _drain(factory, paragraphs, budget)
        and await _drain_documents(ctx, kb_id, budget)
    )
    if not drained:
        await send_task(ctx.queue, task_names.PURGE_KNOWLEDGE_BASE, kb_id)
        return False
    await _delete_kb_row(factory, kb_id, grants)
    return True
