"""向量化与收尾（真实 PostgreSQL + pgvector）：重建期间旧版本照常服务、重试与失败、分次续跑、
中途加入的迁移空间、收尾时发现缺向量、租约丢失、停用文档。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest

from app.core.config import Settings
from app.knowledge import task_names
from app.knowledge.enums import DocumentStage, DocumentStatus
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest import embedding
from app.knowledge.ingest.chunk_stage import run_chunk_stage
from app.knowledge.ingest.embedding import run_embed_stage
from app.knowledge.ingest.finalize import FinalizeOutcome, finalize_document
from app.knowledge.ingest.stages import StageClaim, TransientStageError, claim_stage
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.knowledge.vectors import SpaceLayout, ensure_space_partition
from app.model_hub.domain import EmbedRequest, EmbedResponse, ModelGatewayError
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.knowledge_ingest_support import (
    DIMS,
    Factory,
    IngestHarness,
    count_vectors,
    create_kb,
    enabled_vectors,
    load_chunks,
    load_document,
    load_kb,
    load_paragraphs,
    make_harness,
    seed_upload,
    store_blocks,
    update_rows,
)
from tests.helpers.knowledge_seed import seed_chunks, seed_document, seed_vectors

pytestmark = pytest.mark.integration

CONTENTS = ("安装前先准备依赖", "配置网关的访问密钥", "常见问题与排查", "升级注意事项", "卸载步骤")


@pytest.fixture
def harness(test_settings: Settings, pg_session_factory: Factory) -> IngestHarness:
    return make_harness(test_settings, pg_session_factory)


@pytest.fixture
def small_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """每批 2 条、每次任务最多 2 条：几条分块就要跑好几次。"""
    monkeypatch.setattr(embedding, "EMBED_BATCH_SIZE", 2)
    monkeypatch.setattr(embedding, "EMBED_RUN_LIMIT", 2)


async def document(factory: Factory, document_id: uuid.UUID) -> DocumentTable:
    row = await load_document(factory, document_id)
    assert row is not None
    return row


async def seed_built(
    harness: IngestHarness,
    contents: tuple[str, ...] = CONTENTS,
    *,
    kb_id: uuid.UUID | None = None,
    **fields: object,
) -> tuple[uuid.UUID, uuid.UUID]:
    """已经分好块、等着向量化的新文档：stage = embed，build_version = 1。"""
    kb_id, document_id = await seed_upload(
        harness,
        uuid.uuid4().bytes,
        kb_id=kb_id,
        stage=DocumentStage.EMBED,
        build_version=1,
        **fields,
    )
    async with harness.factory() as session:
        row = await session.get(DocumentTable, document_id)
        assert row is not None
        await seed_chunks(session, row, contents, doc_version=1, enabled=False)
        await session.commit()
    return kb_id, document_id


async def embed_until_settled(harness: IngestHarness, document_id: uuid.UUID) -> int:
    """反复执行向量化，直到文档不再是 processing，返回执行次数。"""
    for run in range(1, 11):
        await run_embed_stage(harness.ctx, document_id)
        if (await document(harness.factory, document_id)).status != DocumentStatus.PROCESSING.value:
            return run
    raise AssertionError("向量化 10 次仍未完成")


def layout(harness: IngestHarness, space_id: int) -> SpaceLayout:
    return SpaceLayout.from_space(harness.hub.spaces[space_id])


async def test_rebuild_serves_old_version_until_finalize(harness: IngestHarness) -> None:
    async with harness.factory() as session:
        kb = await session.get(KnowledgeBaseTable, await create_kb(harness))
        assert kb is not None
        ready = await seed_document(session, kb)
        await seed_chunks(session, ready, ("旧内容甲", "旧内容乙"))
        await seed_vectors(session, kb_id=kb.id, layout=layout(harness, 1), hub=harness.hub)
        await session.commit()
    document_id = ready.id
    store_blocks(harness, document_id, ["新内容一。", "新内容二。"])
    await update_rows(
        harness.factory,
        DocumentTable,
        [document_id],
        status=DocumentStatus.PROCESSING.value,
        stage=DocumentStage.CHUNK.value,
    )

    await run_chunk_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.active_version, row.build_version) == (1, 2)
    chunks = await load_chunks(harness.factory, document_id)
    assert [(c.doc_version, c.enabled) for c in chunks] == [(1, True), (1, True), (2, False)]
    assert await enabled_vectors(harness.factory, document_id) == {True}

    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.active_version, row.build_version) == (
        DocumentStatus.READY.value,
        2,
        None,
    )
    chunks = await load_chunks(harness.factory, document_id)
    assert [(c.doc_version, c.enabled, c.content) for c in chunks] == [
        (2, True, "新内容一。\n新内容二。")
    ]
    assert {p.doc_version for p in await load_paragraphs(harness.factory, document_id)} == {2}
    assert await count_vectors(harness.factory, document_id) == {1: 1}
    assert await enabled_vectors(harness.factory, document_id) == {True}
    kb_row = await load_kb(harness.factory, kb.id)
    assert kb_row is not None and kb_row.chunk_count == 1


async def test_transient_embed_errors_retry_then_fail(harness: IngestHarness) -> None:
    harness.hub.fail_embed_spaces.add(1)
    _, document_id = await seed_built(harness)
    for _ in range(3):
        with pytest.raises(TransientStageError):
            await run_embed_stage(harness.ctx, document_id)
        assert (
            await document(harness.factory, document_id)
        ).status == DocumentStatus.PROCESSING.value
    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage, row.error_code) == (
        DocumentStatus.FAILED.value,
        DocumentStage.EMBED.value,
        DocumentErrorCode.EMBED_FAILED.value,
    )
    assert row.error_detail is not None
    assert "FAKE_EMBED_UNAVAILABLE" in row.error_detail
    assert row.error_detail.endswith("重试后仍失败")
    assert len(harness.hub.embed_calls) == 4


@dataclass
class RejectingHub(FakeModelHub):
    async def embed(self, request: EmbedRequest) -> EmbedResponse:
        self.embed_calls.append(request)
        raise ModelGatewayError(status_code=400, code="EMBED_INPUT_REJECTED")


@dataclass
class ShortHub(FakeModelHub):
    """返回的向量比分块少一条。"""

    async def embed(self, request: EmbedRequest) -> EmbedResponse:
        response = await super().embed(request)
        return EmbedResponse(
            space_id=response.space_id,
            dims=response.dims,
            vectors=response.vectors[:-1],
            usage=response.usage,
            cost_cny=response.cost_cny,
            cache_hits=response.cache_hits,
            latency_ms=response.latency_ms,
        )


@dataclass
class WrongDimsHub(FakeModelHub):
    def vector_for(self, space_id: int, text: str) -> tuple[float, ...]:
        return super().vector_for(space_id, text)[:-1]


@pytest.mark.parametrize(
    ("hub_type", "detail"),
    [
        (RejectingHub, "向量化失败：模型调用失败（EMBED_INPUT_REJECTED）"),
        (ShortHub, "返回的向量数和分块数不一致"),
        (WrongDimsHub, "向量和向量空间的维度不一致"),
    ],
)
async def test_permanent_embed_errors_fail_at_once(
    test_settings: Settings, pg_session_factory: Factory, hub_type: type[FakeModelHub], detail: str
) -> None:
    hub = hub_type()
    hub.add_space(1, dims=DIMS)
    harness = make_harness(test_settings, pg_session_factory, hub=hub)
    _, document_id = await seed_built(harness)
    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.error_code, row.error_detail) == (
        DocumentStatus.FAILED.value,
        DocumentErrorCode.EMBED_FAILED.value,
        detail,
    )
    assert await count_vectors(harness.factory, document_id) == {}


async def test_missing_space_fails(harness: IngestHarness) -> None:
    kb_id = await create_kb(harness, space_id=9)
    _, document_id = await seed_built(harness, kb_id=kb_id)
    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.error_detail) == (DocumentStatus.FAILED.value, "向量空间 9 不存在")


@pytest.mark.usefixtures("small_runs")
async def test_embed_continues_in_later_runs(harness: IngestHarness) -> None:
    _, document_id = await seed_built(harness)
    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.stage, row.attempts, row.lease_token) == (DocumentStage.EMBED.value, 0, None)
    assert await count_vectors(harness.factory, document_id) == {1: 2}
    assert [(task.name, task.args) for task in harness.queue.take()] == [
        (task_names.EMBED_DOCUMENT, (str(document_id),))
    ]
    assert await embed_until_settled(harness, document_id) == 2
    assert (await document(harness.factory, document_id)).status == DocumentStatus.READY.value
    assert await count_vectors(harness.factory, document_id) == {1: len(CONTENTS)}
    assert harness.queue.names() == [task_names.EMBED_DOCUMENT]


@pytest.mark.usefixtures("small_runs")
async def test_space_added_mid_build_gets_vectors(harness: IngestHarness) -> None:
    kb_id, document_id = await seed_built(harness)
    await run_embed_stage(harness.ctx, document_id)
    await update_rows(harness.factory, KnowledgeBaseTable, [kb_id], pending_space_id=2)
    await embed_until_settled(harness, document_id)
    row = await document(harness.factory, document_id)
    assert row.status == DocumentStatus.READY.value
    assert await count_vectors(harness.factory, document_id) == {1: len(CONTENTS), 2: len(CONTENTS)}


async def claim_embed(harness: IngestHarness, document_id: uuid.UUID) -> StageClaim:
    async with harness.factory() as session:
        held = await claim_stage(session, document_id, DocumentStage.EMBED, lease_seconds=300)
        await session.commit()
    assert held is not None
    return held


async def test_finalize_waits_for_every_space(harness: IngestHarness) -> None:
    kb_id, document_id = await seed_built(harness)
    async with harness.factory() as session:
        await seed_vectors(session, kb_id=kb_id, layout=layout(harness, 1), hub=harness.hub)
        await ensure_space_partition(session, layout(harness, 2))
        await session.commit()
    await update_rows(harness.factory, KnowledgeBaseTable, [kb_id], pending_space_id=2)
    held = await claim_embed(harness, document_id)
    async with harness.factory() as session:
        assert await finalize_document(session, held) is FinalizeOutcome.NEEDS_EMBED
        await session.rollback()
    await update_rows(harness.factory, KnowledgeBaseTable, [kb_id], pending_space_id=None)
    stale = StageClaim(held.document_id, held.kb_id, held.stage, uuid.uuid4(), held.attempts)
    async with harness.factory() as session:
        assert await finalize_document(session, stale) is FinalizeOutcome.LOST
        await session.rollback()
    async with harness.factory() as session:
        assert await finalize_document(session, held) is FinalizeOutcome.READY
        await session.commit()
    assert (await document(harness.factory, document_id)).status == DocumentStatus.READY.value


async def test_lost_lease_discards_batch(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def lost(*_args: object, **_kwargs: object) -> bool:
        return False

    monkeypatch.setattr(embedding, "renew_lease", lost)
    _, document_id = await seed_built(harness)
    await run_embed_stage(harness.ctx, document_id)
    assert await count_vectors(harness.factory, document_id) == {}
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage) == (DocumentStatus.PROCESSING.value, DocumentStage.EMBED.value)
    assert harness.queue.sent == []


async def test_disabled_document_stays_disabled(harness: IngestHarness) -> None:
    kb_id, document_id = await seed_built(harness, enabled=False)
    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.status == DocumentStatus.READY.value
    assert {c.enabled for c in await load_chunks(harness.factory, document_id)} == {False}
    assert await enabled_vectors(harness.factory, document_id) == {False}
    kb = await load_kb(harness.factory, kb_id)
    assert kb is not None and (kb.chunk_count, kb.document_count) == (0, 1)


async def test_missing_build_version_goes_back_to_chunk(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"x", stage=DocumentStage.EMBED)
    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage, row.lease_token) == (
        DocumentStatus.PROCESSING.value,
        DocumentStage.CHUNK.value,
        None,
    )
    assert harness.queue.names() == [task_names.CHUNK_DOCUMENT]
