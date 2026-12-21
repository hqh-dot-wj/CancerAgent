"""巡检（真实 PostgreSQL）：补投卡住的阶段、补投删除、清理过期上传；
每类有上限，2 分钟内不重复补投。"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func

from app.core.config import Settings
from app.knowledge import task_names
from app.knowledge.enums import DocumentStage, DocumentStatus, KnowledgeBaseStatus
from app.knowledge.ingest import reconcile
from app.knowledge.ingest.reconcile import ReconcileReport, reconcile_ingest
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from tests.helpers.knowledge_ingest_support import (
    Factory,
    IngestHarness,
    age_rows,
    create_kb,
    load_document,
    load_kb,
    make_harness,
    seed_upload,
    update_rows,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def harness(test_settings: Settings, pg_session_factory: Factory) -> IngestHarness:
    return make_harness(test_settings, pg_session_factory)


def sent(harness: IngestHarness) -> set[tuple[str, tuple[str | int, ...]]]:
    return {(task.name, task.args) for task in harness.queue.take()}


async def add_document(
    harness: IngestHarness, kb_id: uuid.UUID, stage: DocumentStage, **fields: object
) -> uuid.UUID:
    _, document_id = await seed_upload(
        harness,
        uuid.uuid4().bytes,
        kb_id=kb_id,
        name=f"{uuid.uuid4().hex}.txt",
        stage=stage,
        **fields,
    )
    return document_id


async def test_stale_stages_are_resent_once(harness: IngestHarness) -> None:
    kb_id = await create_kb(harness)
    parse = await add_document(harness, kb_id, DocumentStage.PARSE)
    chunk = await add_document(harness, kb_id, DocumentStage.CHUNK)
    embed = await add_document(harness, kb_id, DocumentStage.EMBED)
    submit = await add_document(harness, kb_id, DocumentStage.OCR)
    poll = await add_document(harness, kb_id, DocumentStage.OCR, ocr_jobs={"jobs": ["job-1"]})
    fresh = await add_document(harness, kb_id, DocumentStage.PARSE)
    leased = await add_document(harness, kb_id, DocumentStage.PARSE)
    failed = await add_document(harness, kb_id, DocumentStage.PARSE)
    await update_rows(harness.factory, DocumentTable, [failed], status=DocumentStatus.FAILED.value)
    await update_rows(
        harness.factory,
        DocumentTable,
        [leased],
        lease_token=uuid.uuid4(),
        lease_until=func.now() + timedelta(minutes=5),
    )
    stale = [parse, chunk, embed, submit, poll, leased, failed]
    await age_rows(harness.factory, DocumentTable, stale)

    report = await reconcile_ingest(harness.ctx)
    assert report == ReconcileReport(stages=5)
    assert sent(harness) == {
        (task_names.PARSE_DOCUMENT, (str(parse),)),
        (task_names.CHUNK_DOCUMENT, (str(chunk),)),
        (task_names.EMBED_DOCUMENT, (str(embed),)),
        (task_names.OCR_SUBMIT_DOCUMENT, (str(submit),)),
        (task_names.OCR_POLL_DOCUMENT, (str(poll),)),
    }
    row = await load_document(harness.factory, fresh)
    assert row is not None and row.stage == DocumentStage.PARSE.value
    # 补投时刷新了 updated_at：队列积压时 2 分钟内不会重复补投
    assert await reconcile_ingest(harness.ctx) == ReconcileReport()
    assert harness.queue.sent == []


async def test_expired_lease_is_resent(harness: IngestHarness) -> None:
    kb_id = await create_kb(harness)
    crashed = await add_document(harness, kb_id, DocumentStage.EMBED)
    await update_rows(
        harness.factory,
        DocumentTable,
        [crashed],
        lease_token=uuid.uuid4(),
        lease_until=func.now() - timedelta(minutes=5),
        updated_at=func.now() - timedelta(minutes=10),
    )
    assert (await reconcile_ingest(harness.ctx)).stages == 1
    assert sent(harness) == {(task_names.EMBED_DOCUMENT, (str(crashed),))}


async def test_deletions_are_resent(harness: IngestHarness) -> None:
    kb_id = await create_kb(harness)
    stuck = await add_document(harness, kb_id, DocumentStage.PARSE)
    recent = await add_document(harness, kb_id, DocumentStage.PARSE)
    doomed_kb = await create_kb(harness, name="要删的库")
    inside = await add_document(harness, doomed_kb, DocumentStage.PARSE)
    deleting = DocumentStatus.DELETING.value
    await update_rows(
        harness.factory, DocumentTable, [stuck, recent, inside], status=deleting, stage=None
    )
    await update_rows(
        harness.factory, KnowledgeBaseTable, [doomed_kb], status=KnowledgeBaseStatus.DELETING.value
    )
    await age_rows(harness.factory, DocumentTable, [stuck, inside])
    await age_rows(harness.factory, KnowledgeBaseTable, [doomed_kb])

    report = await reconcile_ingest(harness.ctx)
    assert report == ReconcileReport(purges=1, knowledge_bases=1)
    # 知识库在删除中时，它的文档由 purge_knowledge_base 一起删，不单独补投
    assert sent(harness) == {
        (task_names.PURGE_DOCUMENT, (str(stuck),)),
        (task_names.PURGE_KNOWLEDGE_BASE, (str(doomed_kb),)),
    }
    assert await reconcile_ingest(harness.ctx) == ReconcileReport()


async def test_expired_uploads_are_removed(harness: IngestHarness) -> None:
    kb_id = await create_kb(harness)
    expired = await add_document(harness, kb_id, DocumentStage.PARSE)
    pending = await add_document(harness, kb_id, DocumentStage.PARSE)
    ready = await add_document(harness, kb_id, DocumentStage.PARSE)
    await update_rows(
        harness.factory,
        DocumentTable,
        [expired, pending],
        status=DocumentStatus.UPLOADING.value,
        stage=None,
    )
    await update_rows(
        harness.factory, DocumentTable, [ready], status=DocumentStatus.READY.value, stage=None
    )
    ttl_minutes = harness.ctx.settings.knowledge_upload_url_ttl_seconds / 60
    await age_rows(
        harness.factory, DocumentTable, [expired], minutes=ttl_minutes + 61, column="created_at"
    )
    await age_rows(
        harness.factory, DocumentTable, [pending], minutes=ttl_minutes + 59, column="created_at"
    )
    expired_row = await load_document(harness.factory, expired)
    assert expired_row is not None
    raw_key = expired_row.storage_key

    assert (await reconcile_ingest(harness.ctx)).expired_uploads == 1
    assert await load_document(harness.factory, expired) is None
    assert raw_key not in harness.storage.objects
    assert await load_document(harness.factory, pending) is not None
    kb = await load_kb(harness.factory, kb_id)
    assert kb is not None and kb.document_count == 2


async def test_storage_outage_postpones_upload_cleanup(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unavailable(prefix: str) -> int:
        raise ConnectionError(prefix)

    kb_id = await create_kb(harness)
    expired = await add_document(harness, kb_id, DocumentStage.PARSE)
    await update_rows(
        harness.factory, DocumentTable, [expired], status=DocumentStatus.UPLOADING.value, stage=None
    )
    await age_rows(harness.factory, DocumentTable, [expired], minutes=24 * 60, column="created_at")
    monkeypatch.setattr(harness.storage, "delete_prefix", unavailable)
    assert await reconcile_ingest(harness.ctx) == ReconcileReport()
    assert await load_document(harness.factory, expired) is not None


async def test_each_round_is_capped(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reconcile, "RECONCILE_LIMIT", 1)
    kb_id = await create_kb(harness)
    first = await add_document(harness, kb_id, DocumentStage.PARSE)
    second = await add_document(harness, kb_id, DocumentStage.PARSE)
    await age_rows(harness.factory, DocumentTable, [first], minutes=20)
    await age_rows(harness.factory, DocumentTable, [second], minutes=10)
    assert (await reconcile_ingest(harness.ctx)).stages == 1
    assert sent(harness) == {(task_names.PARSE_DOCUMENT, (str(first),))}
    assert (await reconcile_ingest(harness.ctx)).stages == 1
    assert sent(harness) == {(task_names.PARSE_DOCUMENT, (str(second),))}
