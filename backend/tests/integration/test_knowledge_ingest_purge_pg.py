"""删除（真实 PostgreSQL）：purge_document、purge_knowledge_base 删干净行、向量、对象和授权，
分批续跑，对象存储失败时留下行等重试。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.storage import parsed_blocks_key, parsed_markdown_key
from app.iam.permissions import EVERYONE, Level, ResourceType
from app.iam.ports import GrantRecord
from app.iam.repo import SqlAlchemyIamStore
from app.knowledge import task_names
from app.knowledge.enums import DocumentStatus, KnowledgeBaseStatus
from app.knowledge.ingest import purge
from app.knowledge.ingest.purge import purge_document, purge_knowledge_base
from app.knowledge.ingest.stages import TransientStageError
from app.knowledge.tables import (
    ChunkTable,
    ChunkVectorTable,
    DocumentTable,
    KnowledgeBaseTable,
    ParagraphTable,
    TermTable,
)
from app.knowledge.vectors import SpaceLayout
from tests.helpers.knowledge_ingest_support import (
    Factory,
    IngestHarness,
    count_vectors,
    create_kb,
    load_chunks,
    load_document,
    load_kb,
    make_harness,
    update_rows,
)
from tests.helpers.knowledge_seed import SEED_OWNER_ID, seed_chunks, seed_document, seed_vectors

pytestmark = pytest.mark.integration


@pytest.fixture
def harness(test_settings: Settings, pg_session_factory: Factory) -> IngestHarness:
    return make_harness(test_settings, pg_session_factory)


async def seed_ready(
    harness: IngestHarness, kb_id: uuid.UUID, contents: tuple[str, ...], *, name: str = "手册.txt"
) -> uuid.UUID:
    """就绪的文档：分块、向量（空间 1）、原文件和解析结果都在。"""
    layout = SpaceLayout.from_space(harness.hub.spaces[1])
    async with harness.factory() as session:
        kb = await session.get(KnowledgeBaseTable, kb_id)
        assert kb is not None
        document = await seed_document(session, kb, name=name)
        await seed_chunks(session, document, contents)
        await seed_vectors(session, kb_id=kb_id, layout=layout, hub=harness.hub)
        await session.commit()
    document_id = str(document.id)
    harness.storage.upload(document.storage_key, b"raw")
    harness.storage.upload(parsed_blocks_key(document_id), b"{}")
    harness.storage.upload(parsed_markdown_key(document_id), b"md")
    return document.id


def objects_of(harness: IngestHarness, owner: uuid.UUID) -> list[str]:
    return [key for key in harness.storage.objects if str(owner) in key]


async def count_rows(factory: Factory, table: Any, **where: object) -> int:
    columns = [getattr(table, name) == value for name, value in where.items()]
    async with factory() as session:
        stmt = select(func.count()).select_from(table).where(*columns)
        return (await session.execute(stmt)).scalar_one()


async def test_purge_document_removes_rows_vectors_and_objects(harness: IngestHarness) -> None:
    kb_id = await create_kb(harness)
    doomed = await seed_ready(harness, kb_id, ("甲一", "甲二", "甲三"))
    kept = await seed_ready(harness, kb_id, ("乙一", "乙二"), name="b.txt")
    await update_rows(
        harness.factory, DocumentTable, [doomed], status=DocumentStatus.DELETING.value
    )

    assert await purge_document(harness.ctx, doomed)
    assert await load_document(harness.factory, doomed) is None
    assert await load_chunks(harness.factory, doomed) == []
    assert await count_rows(harness.factory, ParagraphTable, document_id=doomed) == 0
    assert await count_vectors(harness.factory, doomed) == {}
    assert objects_of(harness, doomed) == []
    assert len(await load_chunks(harness.factory, kept)) == 2
    assert await count_vectors(harness.factory, kept) == {1: 2}
    assert len(objects_of(harness, kept)) == 3
    kb = await load_kb(harness.factory, kb_id)
    assert kb is not None and (kb.chunk_count, kb.document_count) == (2, 1)
    assert harness.queue.sent == []


async def test_purge_document_ignores_live_document(harness: IngestHarness) -> None:
    kb_id = await create_kb(harness)
    document_id = await seed_ready(harness, kb_id, ("甲一",))
    assert await purge_document(harness.ctx, document_id)
    assert await purge_document(harness.ctx, uuid.uuid4())
    assert await load_document(harness.factory, document_id) is not None
    assert len(objects_of(harness, document_id)) == 3


async def test_purge_document_continues_in_batches(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(purge, "PURGE_BATCH", 1)
    monkeypatch.setattr(purge, "PURGE_BATCHES_PER_RUN", 2)
    kb_id = await create_kb(harness)
    document_id = await seed_ready(harness, kb_id, ("甲一", "甲二", "甲三"))
    await update_rows(
        harness.factory, DocumentTable, [document_id], status=DocumentStatus.DELETING.value
    )
    runs = 1
    while not await purge_document(harness.ctx, document_id):
        runs += 1
        assert runs < 10
    assert runs > 1
    assert harness.queue.names() == [task_names.PURGE_DOCUMENT] * (runs - 1)
    assert harness.queue.sent[0].args == (str(document_id),)
    assert await load_document(harness.factory, document_id) is None
    assert objects_of(harness, document_id) == []


async def test_storage_failure_keeps_row_for_retry(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unavailable(prefix: str) -> int:
        raise ConnectionError(prefix)

    kb_id = await create_kb(harness)
    document_id = await seed_ready(harness, kb_id, ("甲一",))
    await update_rows(
        harness.factory, DocumentTable, [document_id], status=DocumentStatus.DELETING.value
    )
    monkeypatch.setattr(harness.storage, "delete_prefix", unavailable)
    with pytest.raises(TransientStageError):
        await purge_document(harness.ctx, document_id)
    row = await load_document(harness.factory, document_id)
    assert row is not None and row.status == DocumentStatus.DELETING.value
    assert await load_chunks(harness.factory, document_id) == []


async def grant(factory: Factory, kb_id: uuid.UUID) -> None:
    async with factory() as session:
        await SqlAlchemyIamStore(session).upsert_resource_grant(
            GrantRecord(
                resource_type=ResourceType.KNOWLEDGE_BASE,
                resource_id=str(kb_id),
                subject=EVERYONE,
                level=Level.VIEW,
                granted_by=SEED_OWNER_ID,
                granted_at=datetime.now(UTC),
            )
        )
        await session.commit()


async def grants_of(factory: Factory, kb_id: uuid.UUID) -> int:
    async with factory() as session:
        store = SqlAlchemyIamStore(session)
        return len(await store.list_resource_grants(ResourceType.KNOWLEDGE_BASE, str(kb_id)))


async def seed_doomed_kb(harness: IngestHarness) -> tuple[uuid.UUID, list[uuid.UUID]]:
    kb_id = await create_kb(harness)
    ready = await seed_ready(harness, kb_id, ("甲一", "甲二", "甲三"))
    other = await seed_ready(harness, kb_id, ("乙一",), name="b.txt")
    await update_rows(harness.factory, DocumentTable, [other], status=DocumentStatus.FAILED.value)
    async with harness.factory() as session:
        session.add(TermTable(kb_id=kb_id, term="灵犀平台", created_by=SEED_OWNER_ID))
        await session.commit()
    await grant(harness.factory, kb_id)
    await update_rows(
        harness.factory, KnowledgeBaseTable, [kb_id], status=KnowledgeBaseStatus.DELETING.value
    )
    return kb_id, [ready, other]


async def test_purge_knowledge_base_removes_everything(harness: IngestHarness) -> None:
    kb_id, documents = await seed_doomed_kb(harness)
    survivor_kb = await create_kb(harness, name="另一个库")
    survivor = await seed_ready(harness, survivor_kb, ("丙一",))
    await grant(harness.factory, survivor_kb)

    assert await purge_knowledge_base(harness.ctx, kb_id)
    assert await load_kb(harness.factory, kb_id) is None
    assert await grants_of(harness.factory, kb_id) == 0
    for table in (DocumentTable, ParagraphTable, ChunkTable, ChunkVectorTable, TermTable):
        assert await count_rows(harness.factory, table, kb_id=kb_id) == 0
    assert objects_of(harness, kb_id) == []
    assert all(objects_of(harness, document_id) == [] for document_id in documents)
    # 别的库不受影响
    assert await grants_of(harness.factory, survivor_kb) == 1
    assert await count_vectors(harness.factory, survivor) == {1: 1}
    assert len(objects_of(harness, survivor)) == 3


async def test_purge_knowledge_base_ignores_active(harness: IngestHarness) -> None:
    kb_id = await create_kb(harness)
    document_id = await seed_ready(harness, kb_id, ("甲一",))
    assert await purge_knowledge_base(harness.ctx, kb_id)
    assert await load_kb(harness.factory, kb_id) is not None
    row = await load_document(harness.factory, document_id)
    assert row is not None and row.status == DocumentStatus.READY.value


async def test_purge_knowledge_base_continues_in_batches(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(purge, "PURGE_BATCH", 1)
    monkeypatch.setattr(purge, "PURGE_DOCUMENTS_PER_BATCH", 1)
    monkeypatch.setattr(purge, "PURGE_BATCHES_PER_RUN", 2)
    kb_id, _ = await seed_doomed_kb(harness)
    runs = 1
    while not await purge_knowledge_base(harness.ctx, kb_id):
        runs += 1
        assert runs < 20
    assert runs > 1
    assert harness.queue.names() == [task_names.PURGE_KNOWLEDGE_BASE] * (runs - 1)
    assert harness.queue.sent[0].args == (str(kb_id),)
    assert await load_kb(harness.factory, kb_id) is None
    assert await grants_of(harness.factory, kb_id) == 0
