"""OCR 阶段的纯函数：拆作业（页数、字节双上限）、版面块归一与按页合并、退回本地、超时判定、
ocr_jobs 的读写与作废规则、网关错误分类，以及任务注册与路由。"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core.errors import AppError
from app.knowledge import task_names
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest import ocr_tasks
from app.knowledge.ingest.ocr_gateway import (
    GatewayRejectedError,
    poll_failure,
    submit_failure,
)
from app.knowledge.ingest.ocr_merge import (
    OcrJobTooLargeError,
    fallback_document,
    fallback_report,
    fit_job,
    has_text,
    is_timed_out,
    iter_job_pieces,
    job_blocks,
    merge_pages,
    ocr_report,
    page_groups,
    piece_builder,
)
from app.knowledge.ingest.ocr_state import OcrJobs
from app.knowledge.ingest.parsing import Block, BlockKind, ParsedDocument
from app.knowledge.ingest.stages import MAX_STAGE_RETRIES, StageFailure, TransientStageError
from app.model_hub.domain import (
    AsyncJobStatus,
    DocumentParseJobHandle,
    LayoutKind,
    ModelCredentialError,
    ModelGatewayError,
    ModelRateLimitedError,
    ModelUpstreamUnavailableError,
    ParsedLayoutBlock,
    ProtocolKind,
    SovereigntyViolationError,
)
from tests.helpers.knowledge_ocr_support import pdf_page_texts
from tests.helpers.knowledge_parsing_samples import PNG, pdf_bytes
from worker.celery_app import celery_app

pytestmark = pytest.mark.unit

H, P = BlockKind.HEADING, BlockKind.PARAGRAPH
START = datetime(2026, 12, 21, 8, tzinfo=UTC)


def handle(
    status: AsyncJobStatus = AsyncJobStatus.PENDING,
    *,
    cost: float = 0.0,
    model: str = "paddle-vl-parser",
) -> DocumentParseJobHandle:
    return DocumentParseJobHandle(
        provider_id="baidu",
        model_id="m-1",
        model_name=model,
        protocol=ProtocolKind.BAIDU_DOC_PARSE,
        credential_id="c-1",
        endpoint_url="https://aip.test",
        status=status,
        upstream_job_id=f"task-{uuid.uuid4().hex[:8]}",
        cost_cny=cost,
    )


def sized(size_per_page: int, built: list[tuple[int, ...]]) -> Callable[[tuple[int, ...]], bytes]:
    def build(pages: tuple[int, ...]) -> bytes:
        built.append(pages)
        return b"x" * (size_per_page * len(pages))

    return build


# ---------------------------------------------------------------- 拆作业


def test_page_groups_sort_dedupe_and_cap_pages() -> None:
    assert page_groups([7, 1, 3, 3, 9, 2], 2) == [(1, 2), (3, 7), (9,)]
    assert page_groups(range(1, 251), 100) == [
        tuple(range(1, 101)),
        tuple(range(101, 201)),
        tuple(range(201, 251)),
    ]
    assert page_groups([], 100) == []


def test_fit_job_halves_until_bytes_fit() -> None:
    built: list[tuple[int, ...]] = []
    pieces = fit_job((1, 2, 3, 4, 5), sized(10, built), 20)
    assert [pages for pages, _ in pieces] == [(1, 2), (3,), (4, 5)]
    assert all(len(data) <= 20 for _, data in pieces)
    # 超限的整组先建一次量出大小，再拆开各自重建
    assert built[0] == (1, 2, 3, 4, 5)


def test_fit_job_keeps_group_that_fits() -> None:
    assert fit_job((4, 9), lambda _pages: b"ok", 2) == [((4, 9), b"ok")]


def test_single_page_over_byte_limit_cannot_split() -> None:
    with pytest.raises(OcrJobTooLargeError) as info:
        fit_job((3, 8), sized(100, []), 50)
    assert info.value.page == 3


def test_pieces_are_built_group_by_group() -> None:
    built: list[tuple[int, ...]] = []
    pieces = iter_job_pieces(page_groups(range(1, 6), 2), sized(1, built), 10)
    assert next(pieces)[0] == (1, 2)
    assert built == [(1, 2)]
    assert [pages for pages, _ in pieces] == [(3, 4), (5,)]


def test_builder_sends_original_for_all_pages_and_sub_pdf_otherwise() -> None:
    data = pdf_bytes(["first page text", None, "third page text"])
    build = piece_builder(data, is_pdf=True, page_count=3)
    assert build((1, 2, 3)) is data
    # 子 PDF 按传入顺序抽页：第 i 页对应 pages[i]
    assert pdf_page_texts(build((3, 1))) == ["third page text", "first page text"]
    assert piece_builder(PNG, is_pdf=False, page_count=1)((1,)) is PNG


# ---------------------------------------------------------------- 归一与合并


def layout(page_index: int, kind: LayoutKind, text: str, level: int = 0) -> ParsedLayoutBlock:
    return ParsedLayoutBlock(page_index=page_index, kind=kind, text=text, level=level)


def test_job_blocks_map_kinds_levels_and_pages() -> None:
    items = [
        layout(0, LayoutKind.HEADER, "页眉"),
        layout(0, LayoutKind.TITLE, "第一章"),
        layout(0, LayoutKind.TITLE, "很深的小节", level=9),
        layout(1, LayoutKind.TEXT, "  正文  "),
        layout(1, LayoutKind.TABLE, "| a | b |"),
        layout(1, LayoutKind.FORMULA, "x^2"),
        layout(1, LayoutKind.CODE, "print()"),
        layout(1, LayoutKind.CAPTION, "图 1"),
        layout(1, LayoutKind.IMAGE, "图片说明"),
        layout(1, LayoutKind.FOOTER, "1"),
        layout(1, LayoutKind.OTHER, "印章"),
        layout(1, LayoutKind.TEXT, "   "),
        layout(5, LayoutKind.TEXT, "越界的页"),
        layout(-1, LayoutKind.TEXT, "负的页"),
    ]
    assert job_blocks((3, 7), items) == (
        Block(H, "第一章", 1, 3),
        Block(H, "很深的小节", 6, 3),
        Block(P, "正文", 0, 7),
        Block(BlockKind.TABLE, "| a | b |", 0, 7),
        Block(BlockKind.FORMULA, "x^2", 0, 7),
        Block(BlockKind.CODE, "print()", 0, 7),
        Block(BlockKind.CAPTION, "图 1", 0, 7),
        Block(P, "越界的页", 0, 7),
        Block(P, "负的页", 0, 3),
    )
    assert job_blocks((), items) == ()


def test_merge_uses_ocr_for_ocr_pages_in_page_order() -> None:
    local = ParsedDocument(
        blocks=(
            Block(P, "p1", page=1),
            Block(P, "p3a", page=3),
            Block(P, "p3b", page=3),
            Block(P, "local text on an OCR page", page=4),
        ),
        page_count=4,
        ocr_pages=(2, 4),
        warnings=("w",),
    )
    ocr = [Block(H, "h4", 1, 4), Block(P, "o2", page=2), Block(P, "o4", page=4)]
    merged = merge_pages(local, ocr)
    assert [block.text for block in merged.blocks] == ["p1", "o2", "p3a", "p3b", "h4", "o4"]
    assert (merged.page_count, merged.ocr_pages, merged.warnings) == (4, (2, 4), ("w",))


def test_merge_lifts_ocr_headings_per_page_for_slides() -> None:
    """幻灯片：OCR 页上最高的标题提到 1 级（「01」不算），不挂在上一页的页标题下面。"""
    local = ParsedDocument(
        blocks=(Block(H, "封面", 1, 1), Block(H, "全球出货量", 1, 3), Block(P, "正文", page=3)),
        page_count=4,
        ocr_pages=(2, 4),
        page_titles=True,
    )
    ocr = [
        Block(H, "01", 1, 2),
        Block(H, "市场概况", 2, 2),
        Block(H, "小标题", 3, 2),
        Block(P, "扉页", page=2),
        Block(P, "没有标题的页", page=4),
    ]
    merged = merge_pages(local, ocr)
    assert [(block.text, block.level) for block in merged.blocks if block.page == 2] == [
        ("01", 1),
        ("市场概况", 1),
        ("小标题", 2),
        ("扉页", 0),
    ]
    assert merged.blocks[-1] == Block(P, "没有标题的页", page=4)
    # 不是幻灯片时 OCR 的层级原样保留：扫描页上的小节标题照旧挂在本地页的章标题下面
    plain = merge_pages(replace(local, page_titles=False), ocr)
    assert [block.level for block in plain.blocks if block.page == 2] == [1, 2, 3, 0]


def test_merge_whole_image_is_ocr_only() -> None:
    local = ParsedDocument(blocks=(), page_count=1, ocr_pages=(1,))
    merged = merge_pages(local, [Block(P, "识别出的字", page=1)])
    assert merged.blocks == (Block(P, "识别出的字", page=1),)


def test_ocr_report_fills_model_and_cost() -> None:
    report = ocr_report({"plugin": "pdf", "ocr_model": None}, model="m", cost_cny=0.32)
    assert report == {"plugin": "pdf", "ocr_model": "m", "ocr_cost_cny": 0.32}


# ---------------------------------------------------------------- 退回本地


def test_fallback_keeps_local_blocks_and_adds_warnings() -> None:
    local = ParsedDocument((Block(P, "p1", page=1),), 3, (2, 3), ("pre",))
    result = fallback_document(local, "MODEL_DATA_SOVEREIGNTY_VIOLATION")
    assert (result.blocks, result.page_count, result.ocr_pages) == (local.blocks, 3, (2, 3))
    warnings = ("pre", "ocr_skipped_pages:2,3", "ocr_rejected:MODEL_DATA_SOVEREIGNTY_VIOLATION")
    assert result.warnings == warnings
    report = fallback_report({"plugin": "pdf", "pages_ocr": 2}, result.warnings, cost_cny=0.5)
    assert report == {
        "plugin": "pdf",
        "pages_ocr": 0,
        "ocr_model": None,
        "ocr_cost_cny": 0.5,
        "warnings": list(warnings),
    }


def test_has_text_ignores_blank_blocks() -> None:
    assert has_text(ParsedDocument((Block(P, "字", page=1),), 1))
    assert not has_text(ParsedDocument((Block(P, " \n ", page=1),), 1))
    assert not has_text(ParsedDocument((), 2, (1, 2)))


# ---------------------------------------------------------------- 超时


@pytest.mark.parametrize(("elapsed", "expected"), [(59, False), (60, False), (61, True)])
def test_timeout_counts_from_first_submit(elapsed: int, expected: bool) -> None:
    assert is_timed_out(START, START + timedelta(seconds=elapsed), 60) is expected


def test_not_started_never_times_out() -> None:
    assert not is_timed_out(None, START + timedelta(days=1), 60)


# ---------------------------------------------------------------- ocr_jobs


def test_state_round_trips_through_json() -> None:
    state = (
        OcrJobs()
        .restart(START)
        .added((2, 4), handle())
        .added((9,), handle(AsyncJobStatus.SUCCEEDED, cost=0.2))
    )
    dumped = json.loads(json.dumps(state.dump()))
    assert dumped["version"] == 1
    assert [job["pages"] for job in dumped["jobs"]] == [[2, 4], [9]]
    assert OcrJobs.load(dumped) == state


def test_state_tracks_uncovered_pages_and_progress() -> None:
    state = (
        OcrJobs().added((2, 4), handle()).added((9,), handle(AsyncJobStatus.SUCCEEDED, cost=0.2))
    )
    assert state.uncovered((2, 4, 7, 9)) == (7,)
    assert [job.n for job in state.unfinished()] == [0]
    assert state.first_failed() is None
    done = state.updated(0, handle(AsyncJobStatus.SUCCEEDED, cost=0.1))
    assert done.all_succeeded((2, 4, 9))
    assert not done.all_succeeded((2, 4, 7, 9))
    assert done.cost_cny() == pytest.approx(0.3)


def test_discarded_jobs_free_pages_and_keep_cost() -> None:
    state = (
        OcrJobs()
        .added((1,), handle(AsyncJobStatus.SUCCEEDED, cost=0.1))
        .added((2,), handle(AsyncJobStatus.FAILED, cost=0.2))
        .added((3,), handle(AsyncJobStatus.RUNNING))
    )
    assert state.first_failed() is not None
    failed = state.without_failed()
    assert [job.n for job in failed.jobs] == [0, 2]
    assert failed.uncovered((1, 2, 3)) == (2,)
    assert (failed.spent_cny, failed.cost_cny()) == (pytest.approx(0.2), pytest.approx(0.3))
    timed_out = state.only_succeeded()
    assert timed_out.uncovered((1, 2, 3)) == (2, 3)
    # 作废后序号不复用：结果对象 ocr/{n}.json 不会撞上旧的
    assert timed_out.added((2,), handle()).jobs[-1].n == 3
    assert state.dropped(2).uncovered((1, 2, 3)) == (3,)


def test_model_names_in_page_order() -> None:
    state = (
        OcrJobs()
        .added((5,), handle(model="unlimited-ocr-parser"))
        .added((1,), handle(model="paddle-vl-parser"))
        .added((9,), handle(model="paddle-vl-parser"))
    )
    assert state.model_names() == "paddle-vl-parser,unlimited-ocr-parser"
    assert OcrJobs().model_names() is None


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        {"jobs": ["old"]},
        {"version": 2, "jobs": []},
        {"version": 1, "jobs": [{"n": 0, "pages": [], "handle": {}}]},
        {"version": 1, "jobs": [{"n": 0, "pages": [1], "handle": {"status": "bogus"}}]},
    ],
)
def test_unusable_state_starts_over(raw: dict[str, Any] | None) -> None:
    assert OcrJobs.load(raw) == OcrJobs()


def test_next_number_never_reuses_existing_jobs() -> None:
    raw = {"version": 1, "next_n": 0, "jobs": [{"n": 4, "pages": [1], "handle": handle().dump()}]}
    assert OcrJobs.load(raw).next_n == 5


# ---------------------------------------------------------------- 网关错误分类


@pytest.mark.parametrize(
    "exc",
    [
        SovereigntyViolationError("主模型是云端模型"),
        ModelGatewayError(status_code=501, code="DOC_PARSE_JOB_UNSUPPORTED"),
        AppError(status_code=404, code="MODEL_NOT_FOUND_OR_DISABLED", title="模型不存在"),
        AppError(status_code=400, code="MODEL_ROUTE_DISABLED", title="路由已停用"),
    ],
)
def test_planning_rejections_mean_ocr_unavailable(exc: AppError) -> None:
    failure = submit_failure(exc)
    assert isinstance(failure, GatewayRejectedError)
    assert failure.code == exc.code


@pytest.mark.parametrize(
    "exc",
    [
        ModelRateLimitedError("限流"),
        ModelUpstreamUnavailableError("上游挂了"),
        ModelGatewayError(status_code=504, code="MODEL_UPSTREAM_TIMEOUT"),
        ModelCredentialError("额度用尽", exhausted=True),
    ],
)
def test_transient_errors_are_retried(exc: ModelGatewayError) -> None:
    for failure in (submit_failure(exc), poll_failure(exc)):
        assert isinstance(failure, TransientStageError)
        assert failure.code is DocumentErrorCode.OCR_FAILED
        assert exc.code in failure.detail


@pytest.mark.parametrize(
    "exc",
    [
        ModelCredentialError("密钥无效"),
        ModelGatewayError(status_code=413, code="DOC_PARSE_FILE_TOO_LARGE"),
        ModelGatewayError(status_code=400, code="DOC_PARSE_FILE_EMPTY"),
        ModelGatewayError(status_code=404, code="DOC_PARSE_JOB_MODEL_GONE"),
        ModelGatewayError(status_code=502, code="MODEL_GATEWAY_ERROR"),
    ],
)
def test_permanent_errors_fail(exc: ModelGatewayError) -> None:
    for failure in (submit_failure(exc), poll_failure(exc)):
        assert isinstance(failure, StageFailure)
        assert failure.code is DocumentErrorCode.OCR_FAILED


def test_possibly_sent_submit_fails_without_upstream_text() -> None:
    exc = ModelUpstreamUnavailableError(
        "upstream said boom", request_possibly_sent=True, upstream_detail="secret-body"
    )
    failure = submit_failure(exc)
    assert isinstance(failure, StageFailure)
    assert failure.code is DocumentErrorCode.OCR_FAILED
    assert "MODEL_UPSTREAM_UNAVAILABLE" in failure.detail
    assert "boom" not in failure.detail
    assert "secret" not in failure.detail
    # 查询是幂等的：同样的错误在轮询时照常重试
    assert isinstance(poll_failure(exc), TransientStageError)


# ---------------------------------------------------------------- 任务


@pytest.mark.parametrize("name", [task_names.OCR_SUBMIT_DOCUMENT, task_names.OCR_POLL_DOCUMENT])
def test_ocr_tasks_registered_routed_and_retrying(name: str) -> None:
    task = celery_app.tasks[name]
    assert celery_app.amqp.router.route({}, name)["queue"].name == "ingest-ocr"
    assert tuple(task.autoretry_for) == (TransientStageError,)
    assert task.max_retries == MAX_STAGE_RETRIES


def test_ocr_tasks_run_in_worker_context(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[Callable[[Any], Any]] = []
    monkeypatch.setattr(ocr_tasks, "run_knowledge_task", runs.append)
    ocr_tasks.ocr_submit_document(str(uuid.uuid4()))
    ocr_tasks.ocr_poll_document(str(uuid.uuid4()))
    ocr_tasks.ocr_poll_document("not-a-uuid")
    assert len(runs) == 2
