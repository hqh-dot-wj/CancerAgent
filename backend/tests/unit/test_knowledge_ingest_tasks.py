"""入库任务壳与阶段工具：注册与路由、自动重试、非法 id、网关错误分类、解析报告、补投任务名。"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

import pytest

from app.knowledge import task_names
from app.knowledge.enums import DocumentStage
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest import tasks as ingest_tasks
from app.knowledge.ingest.parse_stage import build_parse_report, with_figure_warnings
from app.knowledge.ingest.parsing import Block, BlockKind, ParsedDocument, ParseDecision
from app.knowledge.ingest.parsing.ir import FigureNote, FigureSkip
from app.knowledge.ingest.reconcile import ReconcileReport, stage_task_for
from app.knowledge.ingest.stages import (
    MAX_STAGE_RETRIES,
    StageFailure,
    TransientStageError,
    describe_gateway_error,
    is_transient_gateway_error,
    send_task,
)
from app.knowledge.text import ANALYZER_VERSION
from app.model_hub.domain import (
    EmbeddingDimensionMismatchError,
    ModelCredentialError,
    ModelGatewayError,
    ModelRateLimitedError,
    ModelUpstreamUnavailableError,
    SovereigntyViolationError,
)
from tests.helpers.knowledge_fakes import RecordingTaskQueue
from worker.celery_app import celery_app

pytestmark = pytest.mark.unit

INGEST_TASKS = {
    task_names.PARSE_DOCUMENT: "ingest-parse",
    task_names.CHUNK_DOCUMENT: "ingest-parse",
    task_names.RETOKENIZE_KNOWLEDGE_BASE: "ingest-parse",
    task_names.EMBED_DOCUMENT: "ingest-embed",
    task_names.PURGE_DOCUMENT: "default",
    task_names.PURGE_KNOWLEDGE_BASE: "default",
    task_names.RECONCILE_INGEST: "default",
}
RETRYING = (
    task_names.PARSE_DOCUMENT,
    task_names.CHUNK_DOCUMENT,
    task_names.EMBED_DOCUMENT,
    task_names.PURGE_DOCUMENT,
    task_names.PURGE_KNOWLEDGE_BASE,
)


@pytest.mark.parametrize(("name", "queue"), sorted(INGEST_TASKS.items()))
def test_tasks_registered_and_routed(name: str, queue: str) -> None:
    assert name in celery_app.tasks
    route = celery_app.amqp.router.route({}, name)
    assert route["queue"].name == queue


@pytest.mark.parametrize("name", RETRYING)
def test_stage_tasks_retry_transient_errors(name: str) -> None:
    task = celery_app.tasks[name]
    assert tuple(task.autoretry_for) == (TransientStageError,)
    assert task.max_retries == MAX_STAGE_RETRIES


@pytest.fixture
def recorded_runs(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[Any], Any]]:
    runs: list[Callable[[Any], Any]] = []

    def fake_run(fn: Callable[[Any], Any]) -> Any:
        runs.append(fn)
        return ReconcileReport(stages=2)

    monkeypatch.setattr(ingest_tasks, "run_knowledge_task", fake_run)
    return runs


def test_invalid_id_is_ignored(
    recorded_runs: list[Callable[[Any], Any]], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        ingest_tasks.parse_document("not-a-uuid")
        ingest_tasks.purge_knowledge_base("")
        ingest_tasks.retokenize_knowledge_base(str(uuid.uuid4()), "bad-cursor")
    # 游标不合法时从头重算，不影响任务本身
    assert len(recorded_runs) == 1
    assert "not-a-uuid" in caplog.text


def test_valid_ids_run_in_worker_context(recorded_runs: list[Callable[[Any], Any]]) -> None:
    document_id = str(uuid.uuid4())
    for task in (
        ingest_tasks.parse_document,
        ingest_tasks.chunk_document,
        ingest_tasks.embed_document,
        ingest_tasks.purge_document,
        ingest_tasks.purge_knowledge_base,
    ):
        task(document_id)
    ingest_tasks.retokenize_knowledge_base(document_id)
    assert len(recorded_runs) == 6


def test_reconcile_returns_counts(recorded_runs: list[Callable[[Any], Any]]) -> None:
    assert ingest_tasks.reconcile_ingest() == {
        "stages": 2,
        "purges": 0,
        "expired_uploads": 0,
        "knowledge_bases": 0,
    }


@pytest.mark.parametrize(
    ("error", "transient"),
    [
        (ModelRateLimitedError("限流"), True),
        (ModelUpstreamUnavailableError("上游不可用"), True),
        (ModelGatewayError(status_code=504, code="TIMEOUT"), True),
        (ModelGatewayError(status_code=400, code="BAD_INPUT"), False),
        (ModelGatewayError(status_code=404, code="EMBEDDING_SPACE_NOT_FOUND"), False),
        (SovereigntyViolationError("不出域"), False),
        (ModelCredentialError("密钥无效"), False),
        (EmbeddingDimensionMismatchError(expected=8, actual=4, model_name="m"), False),
    ],
)
def test_gateway_error_classification(error: ModelGatewayError, transient: bool) -> None:
    assert is_transient_gateway_error(error) is transient


def test_gateway_error_description_omits_upstream_detail() -> None:
    error = ModelUpstreamUnavailableError("https://secret.example 返回 500")
    description = describe_gateway_error(error)
    assert error.code in description
    assert "secret" not in description


def test_stage_errors_carry_document_codes() -> None:
    failure = StageFailure("PARSE_FAILED", "坏了")
    assert failure.code is DocumentErrorCode.PARSE_FAILED
    assert failure.args == ("PARSE_FAILED", "坏了")
    with pytest.raises(ValueError, match="NOT_A_CODE"):
        TransientStageError("NOT_A_CODE", "x")


async def test_send_task_stringifies_ids_and_tolerates_broker_failure() -> None:
    queue = RecordingTaskQueue()
    document_id = uuid.uuid4()
    assert await send_task(queue, task_names.CHUNK_DOCUMENT, document_id, 3)
    assert queue.sent[0].args == (str(document_id), 3)
    queue.fail = True
    assert not await send_task(queue, task_names.CHUNK_DOCUMENT, document_id)


@pytest.mark.parametrize(
    ("stage", "has_jobs", "name"),
    [
        (DocumentStage.PARSE, False, task_names.PARSE_DOCUMENT),
        (DocumentStage.CHUNK, False, task_names.CHUNK_DOCUMENT),
        (DocumentStage.EMBED, True, task_names.EMBED_DOCUMENT),
        (DocumentStage.OCR, False, task_names.OCR_SUBMIT_DOCUMENT),
        (DocumentStage.OCR, True, task_names.OCR_POLL_DOCUMENT),
    ],
)
def test_reconcile_task_for_stage(stage: DocumentStage, has_jobs: bool, name: str) -> None:
    assert stage_task_for(stage, has_ocr_jobs=has_jobs) == name


BLOCKS = (Block(BlockKind.PARAGRAPH, "正文", page=1),)


def test_parse_report_without_ocr() -> None:
    parsed = ParsedDocument(BLOCKS, page_count=None)
    decision = ParseDecision((), False, None, ())
    assert build_parse_report("text", parsed, decision) == {
        "plugin": "text",
        "pages_total": None,
        "pages_local": None,
        "pages_ocr": 0,
        "ocr_whole_file": False,
        "ocr_model": None,
        "ocr_cost_cny": 0.0,
        "warnings": [],
        "analyzer_version": ANALYZER_VERSION,
    }


FIGURES = (
    FigureNote(1, 1, "a", None),
    FigureNote(1, 1, None, FigureSkip.SMALL),
    FigureNote(1, 2, None, FigureSkip.PLACEHOLDER),
)


def test_parse_report_counts_figures_when_plugin_does() -> None:
    decision = ParseDecision((), False, None, ())
    plain = build_parse_report("xlsx", ParsedDocument(BLOCKS, page_count=1), decision)
    assert "figures" not in plain
    parsed = ParsedDocument(BLOCKS, page_count=2, figures=FIGURES)
    assert build_parse_report("pdf", parsed, decision)["figures"] == {
        "found": 3,
        "content": 1,
        "filtered": {"small": 1},
        "unreadable": {"placeholder": 1},
    }


def test_figure_warnings_join_parsed_warnings() -> None:
    parsed = ParsedDocument(
        BLOCKS, page_count=2, warnings=("ocr_skipped_pages:2",), figures=FIGURES
    )
    assert with_figure_warnings(parsed).warnings == (
        "ocr_skipped_pages:2",
        "figures_not_described:1",
        "figures_unreadable:1",
    )
    quiet = ParsedDocument(BLOCKS, page_count=1, figures=(FIGURES[1],))
    assert with_figure_warnings(quiet) is quiet
    assert with_figure_warnings(ParsedDocument(BLOCKS, page_count=1)).warnings == ()


def test_parse_report_page_counts() -> None:
    parsed = ParsedDocument(BLOCKS, page_count=5, ocr_pages=(2, 4))
    partial = build_parse_report("pdf", parsed, ParseDecision((2, 4), False, None, ()))
    assert (partial["pages_total"], partial["pages_local"], partial["pages_ocr"]) == (5, 3, 2)
    whole = build_parse_report("pdf", parsed, ParseDecision((), True, None, ()))
    assert (whole["pages_local"], whole["pages_ocr"], whole["ocr_whole_file"]) == (0, 5, True)
    skipped = build_parse_report(
        "pdf", parsed, ParseDecision((), False, None, ("ocr_skipped_pages:2,4",))
    )
    assert (skipped["pages_local"], skipped["pages_ocr"]) == (3, 0)
    assert skipped["warnings"] == ["ocr_skipped_pages:2,4"]
