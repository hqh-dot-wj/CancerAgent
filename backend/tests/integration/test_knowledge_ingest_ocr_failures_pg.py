"""OCR 阶段的失败与恢复（真实 PostgreSQL + 替身）：网关拒绝时退回本地或 OCR_UNAVAILABLE、
可能已送达的提交不重提、可重试错误、提交中途崩溃后由轮询补交、超时、租约丢失、查询报永久错误。"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest

from app.core.config import Settings
from app.core.storage import parsed_blocks_key
from app.knowledge import task_names
from app.knowledge.bases_service import restart_values
from app.knowledge.enums import DocumentStage, DocumentStatus, ParseMode
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.ocr_stage import run_ocr_poll_stage, run_ocr_submit_stage
from app.knowledge.ingest.parse_stage import run_parse_stage
from app.knowledge.ingest.parsing import load_blocks
from app.knowledge.ingest.reconcile import reconcile_ingest
from app.knowledge.ingest.stages import TransientStageError
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.model_hub.domain import (
    AsyncJobStatus,
    ModelGatewayError,
    ModelRateLimitedError,
    ModelUpstreamUnavailableError,
    SovereigntyViolationError,
)
from tests.helpers.knowledge_ingest_support import (
    OCR_ROUTE,
    Factory,
    IngestHarness,
    age_rows,
    create_kb,
    load_document,
    seed_upload,
    update_rows,
)
from tests.helpers.knowledge_ocr_support import (
    ScriptedOcrHub,
    echo_pdf_pages,
    end_hold,
    ocr_harness,
    sent_names,
)
from tests.helpers.knowledge_parsing_samples import PNG, pdf_bytes

pytestmark = pytest.mark.integration

TEXT_ONE = "Product manual page one explains the setup steps."
TEXT_THREE = "Page three covers maintenance and safety notes."
SCANNED = pdf_bytes([TEXT_ONE, "alpha", TEXT_THREE, "omega"])
ALL_SCANNED = pdf_bytes(["alpha", "omega"])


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


async def assert_failed(
    harness: IngestHarness, document_id: uuid.UUID, code: DocumentErrorCode
) -> DocumentTable:
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage) == (DocumentStatus.FAILED.value, DocumentStage.OCR.value)
    assert row.error_code == code.value
    assert harness.queue.take() == []
    return row


def scripted(**fields: Any) -> ScriptedOcrHub:
    return ScriptedOcrHub(ocr_handler=echo_pdf_pages, **fields)


# ---------------------------------------------------------------- 网关拒绝（第 4.4 节）


@pytest.mark.parametrize(
    "error",
    [
        SovereigntyViolationError("主模型是云端模型"),
        ModelGatewayError(status_code=501, code="DOC_PARSE_JOB_UNSUPPORTED"),
    ],
)
async def test_rejected_auto_mode_falls_back_to_local(
    test_settings: Settings, pg_session_factory: Factory, error: ModelGatewayError
) -> None:
    harness = ocr_harness(test_settings, pg_session_factory, hub=scripted(submit_errors={1: error}))
    document_id = await parse_to_ocr(harness)
    await run_ocr_submit_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage) == (DocumentStatus.PROCESSING.value, DocumentStage.CHUNK.value)
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]
    warnings = ["ocr_skipped_pages:2,4", f"ocr_rejected:{error.code}"]
    assert row.parse_report["warnings"] == warnings
    assert (row.parse_report["pages_ocr"], row.parse_report["ocr_model"]) == (0, None)
    blocks, _ = load_blocks(harness.storage.objects[parsed_blocks_key(str(document_id))].data)
    assert [(block.text, block.page) for block in blocks.blocks] == [(TEXT_ONE, 1), (TEXT_THREE, 3)]
    assert list(blocks.warnings) == warnings


async def test_missing_route_falls_back_to_local(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    harness = ocr_harness(test_settings, pg_session_factory)
    document_id = await parse_to_ocr(harness)
    row = await document(harness.factory, document_id)
    await update_rows(harness.factory, KnowledgeBaseTable, [row.kb_id], ocr_model_or_route=None)
    await run_ocr_submit_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert row.parse_report["warnings"][-1] == "ocr_rejected:OCR_ROUTE_MISSING"
    assert harness.hub.parse_submissions == []


@pytest.mark.parametrize(
    ("data", "name", "mode"),
    [
        (PNG, "扫描件.png", ParseMode.AUTO),
        (ALL_SCANNED, "scan.pdf", ParseMode.AUTO),
        (SCANNED, "manual.pdf", ParseMode.OCR),
    ],
)
async def test_rejected_without_local_fallback_is_unavailable(
    test_settings: Settings,
    pg_session_factory: Factory,
    data: bytes,
    name: str,
    mode: ParseMode,
) -> None:
    hub = scripted(submit_errors={1: SovereigntyViolationError("主模型是云端模型")})
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub)
    document_id = await parse_to_ocr(harness, data, name=name, parse_mode=mode.value)
    await run_ocr_submit_stage(harness.ctx, document_id)
    row = await assert_failed(harness, document_id, DocumentErrorCode.OCR_UNAVAILABLE)
    assert "MODEL_DATA_SOVEREIGNTY_VIOLATION" in (row.error_detail or "")


# ---------------------------------------------------------------- 提交失败


async def test_unconfirmed_submit_is_not_resubmitted(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    error = ModelUpstreamUnavailableError("read timeout", request_possibly_sent=True)
    harness = ocr_harness(test_settings, pg_session_factory, hub=scripted(submit_errors={1: error}))
    document_id = await parse_to_ocr(harness)
    await run_ocr_submit_stage(harness.ctx, document_id)
    row = await assert_failed(harness, document_id, DocumentErrorCode.OCR_FAILED)
    assert "MODEL_UPSTREAM_UNAVAILABLE" in (row.error_detail or "")
    assert "read timeout" not in (row.error_detail or "")
    assert row.ocr_jobs is None


async def test_transient_submit_error_without_progress_is_retried(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    hub = scripted(submit_errors={1: ModelRateLimitedError("限流")})
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub)
    document_id = await parse_to_ocr(harness)
    with pytest.raises(TransientStageError):
        await run_ocr_submit_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    # 租约放开、认领次数保留，交给 Celery 退避重试
    assert (row.status, row.lease_token, row.attempts) == (DocumentStatus.PROCESSING.value, None, 1)
    await run_ocr_submit_stage(harness.ctx, document_id)
    assert len(hub.parse_submissions) == 1
    assert sent_names(harness) == [task_names.OCR_POLL_DOCUMENT]


async def test_rate_limit_after_progress_waits_for_next_round(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    hub = scripted(submit_errors={2: ModelRateLimitedError("限流")})
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub, knowledge_ocr_pages_per_job=1)
    document_id = await parse_to_ocr(harness)
    await run_ocr_submit_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.ocr_jobs is not None
    assert ([job["pages"] for job in row.ocr_jobs["jobs"]], row.attempts) == ([[2]], 0)
    assert sent_names(harness) == [task_names.OCR_POLL_DOCUMENT]
    # 下一轮先把没送出的页交上去，再下一轮才查
    await end_hold(harness, document_id)
    await run_ocr_poll_stage(harness.ctx, document_id)
    assert hub.submitted_pages() == [["alpha"], ["omega"]]
    assert hub.poll_calls == 0
    await end_hold(harness, document_id)
    await run_ocr_poll_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value


async def test_crash_mid_submit_is_resumed_by_reconcile(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    hub = scripted(submit_errors={2: RuntimeError("worker 崩溃")})
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub, knowledge_ocr_pages_per_job=1)
    document_id = await parse_to_ocr(harness)
    with pytest.raises(RuntimeError):
        await run_ocr_submit_stage(harness.ctx, document_id)
    assert harness.queue.take() == []
    # 租约到期、行很久没动：巡检看到已有 ocr_jobs，补投轮询；轮询把没送出的页交上去
    await end_hold(harness, document_id)
    await age_rows(harness.factory, DocumentTable, [document_id])
    await reconcile_ingest(harness.ctx)
    assert sent_names(harness) == [task_names.OCR_POLL_DOCUMENT]
    await run_ocr_poll_stage(harness.ctx, document_id)
    assert hub.submitted_pages() == [["alpha"], ["omega"]]
    row = await document(harness.factory, document_id)
    assert row.ocr_jobs is not None
    assert [job["pages"] for job in row.ocr_jobs["jobs"]] == [[2], [4]]


# ---------------------------------------------------------------- 轮询失败、超时、租约


async def test_timeout_fails_and_retry_resubmits_unfinished(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    hub = scripted(ocr_polls_before_done=100)
    harness = ocr_harness(
        test_settings, pg_session_factory, hub=hub, knowledge_ocr_timeout_seconds=60
    )
    document_id = await parse_to_ocr(harness)
    await run_ocr_submit_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.ocr_jobs is not None
    started = row.updated_at - timedelta(hours=2)
    jobs = {**row.ocr_jobs, "started_at": started.isoformat()}
    await update_rows(harness.factory, DocumentTable, [document_id], ocr_jobs=jobs)
    harness.queue.take()
    await end_hold(harness, document_id)
    await run_ocr_poll_stage(harness.ctx, document_id)
    row = await assert_failed(harness, document_id, DocumentErrorCode.OCR_TIMEOUT)
    assert row.error_detail == "OCR 超过 60 秒仍未完成"
    assert row.ocr_jobs is not None
    assert row.ocr_jobs["jobs"] == []  # 没完成的作业作废，重试时重新提交
    await update_rows(
        harness.factory, DocumentTable, [document_id], **restart_values(DocumentStage.OCR)
    )
    await run_ocr_submit_stage(harness.ctx, document_id)
    assert len(hub.parse_submissions) == 2
    row = await document(harness.factory, document_id)
    assert row.ocr_jobs is not None
    assert row.ocr_jobs["started_at"] > started.isoformat()


async def test_lost_lease_during_poll_writes_nothing(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    hub = scripted()
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub)
    document_id = await parse_to_ocr(harness)
    await run_ocr_submit_stage(harness.ctx, document_id)
    harness.queue.take()
    stolen = uuid.uuid4()

    async def steal(_handle: object) -> None:
        await update_rows(harness.factory, DocumentTable, [document_id], lease_token=stolen)

    hub.on_poll = steal
    await end_hold(harness, document_id)
    await run_ocr_poll_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage, row.lease_token) == (
        DocumentStatus.PROCESSING.value,
        DocumentStage.OCR.value,
        stolen,
    )
    assert row.ocr_jobs is not None
    assert row.ocr_jobs["jobs"][0]["handle"]["status"] == AsyncJobStatus.PENDING.value
    assert harness.queue.take() == []


async def test_transient_poll_error_without_progress_is_retried(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    error = ModelUpstreamUnavailableError("上游挂了")
    harness = ocr_harness(test_settings, pg_session_factory, hub=scripted(poll_errors={1: error}))
    document_id = await parse_to_ocr(harness)
    await run_ocr_submit_stage(harness.ctx, document_id)
    harness.queue.take()
    await end_hold(harness, document_id)
    with pytest.raises(TransientStageError):
        await run_ocr_poll_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.lease_token, row.lease_until, row.attempts) == (None, None, 1)
    await run_ocr_poll_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value


async def test_permanent_poll_error_drops_job(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    error = ModelGatewayError(
        status_code=404, code="DOC_PARSE_JOB_MODEL_GONE", title="作业关联的模型或供应商已被移除"
    )
    harness = ocr_harness(test_settings, pg_session_factory, hub=scripted(poll_errors={1: error}))
    document_id = await parse_to_ocr(harness)
    await run_ocr_submit_stage(harness.ctx, document_id)
    harness.queue.take()
    await end_hold(harness, document_id)
    await run_ocr_poll_stage(harness.ctx, document_id)
    row = await assert_failed(harness, document_id, DocumentErrorCode.OCR_FAILED)
    assert "DOC_PARSE_JOB_MODEL_GONE" in (row.error_detail or "")
    assert row.ocr_jobs is not None
    assert row.ocr_jobs["jobs"] == []  # 再也查不出结果：作废，重试时重新提交
