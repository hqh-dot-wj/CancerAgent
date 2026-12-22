"""OCR 阶段（真实 PostgreSQL + 替身）：解析 → 提交 → 轮询 → 合并 → 分块 → 就绪，
按页数拆作业、整份送 OCR、图片，以及作业失败后重试时跳过已成功的作业。"""

from __future__ import annotations

import uuid

import pytest

from app.core.config import Settings
from app.core.storage import parsed_blocks_key, parsed_markdown_key, parsed_ocr_key
from app.knowledge import task_names
from app.knowledge.bases_service import restart_values
from app.knowledge.enums import DocumentStage, DocumentStatus, ParseMode
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.chunk_stage import run_chunk_stage
from app.knowledge.ingest.embedding import run_embed_stage
from app.knowledge.ingest.ocr_lease import POLL_CLAIM_SLACK_SECONDS
from app.knowledge.ingest.ocr_stage import run_ocr_poll_stage, run_ocr_submit_stage
from app.knowledge.ingest.parse_stage import run_parse_stage
from app.knowledge.ingest.parsing import BlockKind, load_blocks
from app.knowledge.tables import DocumentTable
from app.model_hub.domain import AsyncJobStatus, DataResidency, UsagePurpose
from tests.helpers.knowledge_ingest_support import (
    OCR_ROUTE,
    Factory,
    IngestHarness,
    create_kb,
    load_chunks,
    load_document,
    seed_upload,
    update_rows,
)
from tests.helpers.knowledge_ocr_support import (
    OCR_MODEL,
    UPSTREAM_SECRET,
    ScriptedOcrHub,
    echo_image,
    echo_pdf_pages,
    end_hold,
    ocr_harness,
    sent_names,
)
from tests.helpers.knowledge_parsing_samples import PNG, pdf_bytes
from tests.helpers.knowledge_seed import SEED_OWNER_ID

pytestmark = pytest.mark.integration

TEXT_ONE = "Product manual page one explains the setup steps."
TEXT_THREE = "Page three covers maintenance and safety notes."
# 第 2、4 页的文本层不足 20 个字，按扫描页送 OCR；替身 OCR 按页回显这几个字。
# 两页用不同的词：只差数字的话，清洗会当成页眉页脚删掉
SCANNED = pdf_bytes([TEXT_ONE, "alpha", TEXT_THREE, "omega"])


async def document(factory: Factory, document_id: uuid.UUID) -> DocumentTable:
    row = await load_document(factory, document_id)
    assert row is not None
    return row


async def parse_to_ocr(
    harness: IngestHarness, data: bytes = SCANNED, *, name: str = "manual.pdf", **kb_fields: object
) -> uuid.UUID:
    kb_id = await create_kb(harness, ocr_model_or_route=OCR_ROUTE, **kb_fields)
    _, document_id = await seed_upload(harness, data, kb_id=kb_id, name=name)
    await run_parse_stage(harness.ctx, document_id)
    assert sent_names(harness) == [task_names.OCR_SUBMIT_DOCUMENT]
    return document_id


async def poll(harness: IngestHarness, document_id: uuid.UUID) -> None:
    await end_hold(harness, document_id)
    await run_ocr_poll_stage(harness.ctx, document_id)


def stored_blocks(harness: IngestHarness, key: str) -> list[tuple[BlockKind, str, int | None]]:
    doc, _ = load_blocks(harness.storage.objects[key].data)
    return [(block.kind, block.text, block.page) for block in doc.blocks]


def echoed(text: str, page: int) -> list[tuple[BlockKind, str, int | None]]:
    """echo_pdf_pages 对一页的回显，页眉、页脚、图片已经丢掉。"""
    return [
        (BlockKind.HEADING, f"Title {text}", page),
        (BlockKind.PARAGRAPH, f"OCR body of {text} recognized.", page),
        (BlockKind.CAPTION, f"Figure of {text}", page),
    ]


async def test_scanned_pages_go_through_ocr_into_ready(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    hub = ScriptedOcrHub(ocr_handler=echo_pdf_pages, ocr_polls_before_done=1, job_cost=0.25)
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub)
    document_id = await parse_to_ocr(harness)

    await run_ocr_submit_stage(harness.ctx, document_id)
    [request] = hub.parse_submissions
    assert (request.model_or_route, request.filename) == (OCR_ROUTE, "ocr-0.pdf")
    assert request.attribution.user_id == SEED_OWNER_ID
    # 外发开关默认关：只许内部部署的模型
    assert request.attribution.max_data_residency is DataResidency.INTERNAL
    assert hub.submitted_pages() == [["alpha", "omega"]]
    row = await document(harness.factory, document_id)
    assert (request.attribution.purpose, request.attribution.kb_id) == (
        UsagePurpose.OCR,
        str(row.kb_id),
    )
    assert request.attribution.document_id == str(document_id)
    assert row.ocr_jobs is not None
    assert [job["pages"] for job in row.ocr_jobs["jobs"]] == [[2, 4]]
    # 等待期：租约放开但保留到下次轮询，巡检在那之前不补投
    assert (row.lease_token, row.attempts) == (None, 0)
    assert row.lease_until is not None
    [task] = harness.queue.take()
    assert (task.name, task.args) == (task_names.OCR_POLL_DOCUMENT, (str(document_id),))
    assert task.countdown == test_settings.knowledge_ocr_poll_seconds + POLL_CLAIM_SLACK_SECONDS

    await poll(harness, document_id)  # 第一次查：还在跑
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.OCR.value
    assert row.ocr_jobs is not None
    assert row.ocr_jobs["jobs"][0]["handle"]["status"] == AsyncJobStatus.RUNNING.value
    assert sent_names(harness) == [task_names.OCR_POLL_DOCUMENT]

    await poll(harness, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage) == (DocumentStatus.PROCESSING.value, DocumentStage.CHUNK.value)
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]
    report = row.parse_report
    assert (report["ocr_model"], report["ocr_cost_cny"]) == (OCR_MODEL, 0.25)
    assert (report["pages_total"], report["pages_local"], report["pages_ocr"]) == (4, 2, 2)
    assert stored_blocks(harness, parsed_blocks_key(str(document_id))) == [
        (BlockKind.PARAGRAPH, TEXT_ONE, 1),
        *echoed("alpha", 2),
        (BlockKind.PARAGRAPH, TEXT_THREE, 3),
        *echoed("omega", 4),
    ]
    assert stored_blocks(harness, parsed_ocr_key(str(document_id), 0)) == [
        *echoed("alpha", 2),
        *echoed("omega", 4),
    ]
    markdown = harness.storage.objects[parsed_markdown_key(str(document_id))].data.decode()
    assert "## Title alpha" in markdown
    assert "running header" not in markdown

    await run_chunk_stage(harness.ctx, document_id)
    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.status == DocumentStatus.READY.value
    chunks = " ".join(chunk.content for chunk in await load_chunks(harness.factory, document_id))
    assert "OCR body of omega recognized." in chunks


async def test_external_parse_allows_domestic_cloud(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    harness = ocr_harness(test_settings, pg_session_factory)
    document_id = await parse_to_ocr(harness, allow_external_parse=True)
    await run_ocr_submit_stage(harness.ctx, document_id)
    [request] = harness.hub.parse_submissions
    assert request.attribution.max_data_residency is DataResidency.DOMESTIC


async def test_ocr_mode_sends_whole_original_file(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    harness = ocr_harness(test_settings, pg_session_factory)
    document_id = await parse_to_ocr(harness, parse_mode=ParseMode.OCR.value)
    await run_ocr_submit_stage(harness.ctx, document_id)
    [request] = harness.hub.parse_submissions
    # 页数、字节都没超限：直接送原文件，不重建子 PDF
    assert request.file_bytes == SCANNED
    await poll(harness, document_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert row.parse_report["ocr_whole_file"] is True
    assert stored_blocks(harness, parsed_blocks_key(str(document_id))) == [
        *echoed(TEXT_ONE, 1),
        *echoed("alpha", 2),
        *echoed(TEXT_THREE, 3),
        *echoed("omega", 4),
    ]


async def test_image_goes_through_ocr(test_settings: Settings, pg_session_factory: Factory) -> None:
    hub = ScriptedOcrHub(ocr_handler=echo_image)
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub)
    document_id = await parse_to_ocr(harness, PNG, name="扫描件.png")
    await run_ocr_submit_stage(harness.ctx, document_id)
    [request] = hub.parse_submissions
    assert (request.file_bytes, request.filename) == (PNG, "ocr-0.png")
    await poll(harness, document_id)
    assert stored_blocks(harness, parsed_blocks_key(str(document_id))) == [
        (BlockKind.PARAGRAPH, "Image text from ocr-0.png.", 1)
    ]
    assert sent_names(harness) == [task_names.OCR_POLL_DOCUMENT, task_names.CHUNK_DOCUMENT]


async def test_failed_job_fails_document_and_retry_skips_succeeded(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    hub = ScriptedOcrHub(ocr_handler=echo_pdf_pages, failed_jobs={"job-2"}, job_cost=0.1)
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub, knowledge_ocr_pages_per_job=1)
    document_id = await parse_to_ocr(harness)

    await run_ocr_submit_stage(harness.ctx, document_id)
    assert hub.submitted_pages() == [["alpha"], ["omega"]]
    assert [r.filename for r in hub.parse_submissions] == ["ocr-0.pdf", "ocr-1.pdf"]
    assert sent_names(harness) == [task_names.OCR_POLL_DOCUMENT]
    await poll(harness, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage) == (DocumentStatus.FAILED.value, DocumentStage.OCR.value)
    assert row.error_code == DocumentErrorCode.OCR_FAILED.value
    assert row.error_detail == "OCR 作业失败（DOC_PARSE_TASK_FAILED）"
    assert UPSTREAM_SECRET not in (row.error_detail or "")
    # 失败的作业作废，费用照记；成功的作业保留
    assert row.ocr_jobs is not None
    assert [job["n"] for job in row.ocr_jobs["jobs"]] == [0]
    assert row.parse_report["ocr_cost_cny"] == pytest.approx(0.2)
    assert harness.queue.take() == []

    hub.failed_jobs.clear()
    await update_rows(
        harness.factory, DocumentTable, [document_id], **restart_values(DocumentStage.OCR)
    )
    await run_ocr_submit_stage(harness.ctx, document_id)
    assert hub.submitted_pages()[2:] == [["omega"]]
    assert hub.parse_submissions[2].filename == "ocr-2.pdf"
    polls_before = hub.poll_calls
    await poll(harness, document_id)
    assert hub.poll_calls == polls_before + 1  # 已成功的作业不再查
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert row.parse_report["ocr_cost_cny"] == pytest.approx(0.3)
    assert stored_blocks(harness, parsed_blocks_key(str(document_id))) == [
        (BlockKind.PARAGRAPH, TEXT_ONE, 1),
        *echoed("alpha", 2),
        (BlockKind.PARAGRAPH, TEXT_THREE, 3),
        *echoed("omega", 4),
    ]
