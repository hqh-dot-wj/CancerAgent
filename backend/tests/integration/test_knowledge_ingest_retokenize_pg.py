"""术语重算（真实 PostgreSQL）：术语变更后按 term_version 分批重算分块的 tsv，
带游标续跑，不调模型。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import cast, select
from sqlalchemy.dialects.postgresql import TSVECTOR

from app.core.config import Settings
from app.knowledge import task_names
from app.knowledge.enums import KnowledgeBaseStatus
from app.knowledge.ingest import chunk_stage
from app.knowledge.ingest.chunk_stage import retokenize_knowledge_base
from app.knowledge.tables import ChunkTable, KnowledgeBaseTable, TermTable
from app.knowledge.text import ANALYZER_VERSION, TermTrie, build_tsvector
from tests.helpers.knowledge_ingest_support import (
    Factory,
    IngestHarness,
    create_kb,
    load_chunks,
    make_harness,
    update_rows,
)
from tests.helpers.knowledge_seed import SEED_OWNER_ID, seed_chunks, seed_document

pytestmark = pytest.mark.integration

TERM = "灵犀平台"
CONTENTS = ("欢迎使用灵犀平台", "灵犀平台的安装步骤", "常见问题")
TITLE = ("手册",)


@pytest.fixture
def harness(test_settings: Settings, pg_session_factory: Factory) -> IngestHarness:
    return make_harness(test_settings, pg_session_factory)


async def seed_library(harness: IngestHarness) -> tuple[uuid.UUID, uuid.UUID]:
    """分块按 term_version 0（没有术语）生成，然后加一个术语、term_version 升到 1。"""
    kb_id = await create_kb(harness)
    async with harness.factory() as session:
        kb = await session.get(KnowledgeBaseTable, kb_id)
        assert kb is not None
        document = await seed_document(session, kb)
        await seed_chunks(session, document, CONTENTS, title_path=TITLE)
        session.add(TermTable(kb_id=kb_id, term=TERM, created_by=SEED_OWNER_ID))
        await session.commit()
    await update_rows(harness.factory, KnowledgeBaseTable, [kb_id], term_version=1)
    return kb_id, document.id


async def expected(factory: Factory, content: str) -> str:
    """PG 会规范 tsvector 的写法（词位排序），期望值也经它转一次再比。"""
    raw = build_tsvector(TITLE, content, TermTrie([TERM]))
    async with factory() as session:
        return (await session.execute(select(cast(raw, TSVECTOR)))).scalar_one()


async def test_retokenize_recomputes_stale_chunks(harness: IngestHarness) -> None:
    kb_id, document_id = await seed_library(harness)
    before = await load_chunks(harness.factory, document_id)
    assert all(f"'{TERM}'" not in chunk.tsv for chunk in before)

    assert await retokenize_knowledge_base(harness.ctx, kb_id)
    chunks = await load_chunks(harness.factory, document_id)
    assert [chunk.tsv for chunk in chunks] == [
        await expected(harness.factory, content) for content in CONTENTS
    ]
    assert f"'{TERM}'" in chunks[0].tsv
    assert {(chunk.term_version, chunk.analyzer_version) for chunk in chunks} == {
        (1, ANALYZER_VERSION)
    }
    assert harness.queue.sent == []
    assert harness.hub.embed_calls == []


async def test_retokenize_continues_with_cursor(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chunk_stage, "RETOKENIZE_BATCH", 1)
    monkeypatch.setattr(chunk_stage, "RETOKENIZE_BATCHES_PER_RUN", 1)
    kb_id, document_id = await seed_library(harness)
    cursor: uuid.UUID | None = None
    runs = 1
    while not await retokenize_knowledge_base(harness.ctx, kb_id, after=cursor):
        (task,) = harness.queue.take()
        assert task.name == task_names.RETOKENIZE_KNOWLEDGE_BASE
        assert task.args[0] == str(kb_id)
        cursor = uuid.UUID(str(task.args[1]))
        runs += 1
        assert runs < 10
    assert runs == len(CONTENTS) + 1
    chunks = await load_chunks(harness.factory, document_id)
    assert {chunk.term_version for chunk in chunks} == {1}


async def test_retokenize_catches_old_analyzer_version(harness: IngestHarness) -> None:
    kb_id, document_id = await seed_library(harness)
    assert await retokenize_knowledge_base(harness.ctx, kb_id)
    first = (await load_chunks(harness.factory, document_id))[0]
    async with harness.factory() as session:
        row = await session.get(ChunkTable, first.id)
        assert row is not None
        row.analyzer_version = 0
        row.tsv = "'旧'"
        await session.commit()
    assert await retokenize_knowledge_base(harness.ctx, kb_id)
    refreshed = (await load_chunks(harness.factory, document_id))[0]
    assert (refreshed.analyzer_version, refreshed.tsv) == (
        ANALYZER_VERSION,
        await expected(harness.factory, CONTENTS[0]),
    )


async def test_retokenize_skips_deleting_knowledge_base(harness: IngestHarness) -> None:
    kb_id, document_id = await seed_library(harness)
    await update_rows(
        harness.factory, KnowledgeBaseTable, [kb_id], status=KnowledgeBaseStatus.DELETING.value
    )
    assert await retokenize_knowledge_base(harness.ctx, kb_id)
    assert {chunk.term_version for chunk in await load_chunks(harness.factory, document_id)} == {0}
