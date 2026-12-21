"""figure 阶段的轮次、批次、结果记录、汇总与错误分类（knowledge-figures-v1.md 第 5、8 节）。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from app.core.errors import AppError
from app.knowledge.ingest.figures.outcome import (
    EMPTY_OUTPUT,
    Described,
    Failed,
    Rejected,
    classify_error,
    response_outcome,
)
from app.knowledge.ingest.figures.plan import (
    FIGURE_BATCH_SIZE,
    FIGURE_RETRY_BASE_SECONDS,
    MAX_FIGURE_ATTEMPTS,
    CallTarget,
    apply_outcome,
    figure_occurrences,
    figure_report,
    has_pending,
    is_timed_out,
    mark_finished,
    next_batch,
    retry_countdown,
    settle_pending,
    start_round,
    with_item,
)
from app.knowledge.ingest.figures.state import (
    DescriptionKind,
    FigureItem,
    FiguresFile,
    FigureStatus,
    SkipReason,
)
from app.knowledge.ingest.parsing import Block, BlockKind
from app.model_hub.domain import (
    ContentFilteredError,
    ContextLengthExceededError,
    ModelCredentialError,
    ModelGatewayError,
    ModelRateLimitedError,
    ModelUpstreamUnavailableError,
    SovereigntyViolationError,
)
from app.model_hub.domain.exceptions import UpstreamModelNotFoundError
from tests.helpers.knowledge_fakes import chat_response

pytestmark = pytest.mark.unit

CALL = CallTarget("@vision", 1)
A, B, C, D = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)
PENDING = FigureItem(FigureStatus.PENDING)


def described(**fields: Any) -> FigureItem:
    base = FigureItem(
        FigureStatus.DESCRIBED,
        kind=DescriptionKind.TEXT,
        title="文件列表",
        content="| 名称 |",
        target=CALL.target,
        model="qwen-vl-max",
        prompt_version=CALL.prompt_version,
        tokens_in=800,
        tokens_out=200,
        cost_cny=0.002,
        attempts=1,
    )
    return replace(base, **fields)


def figures_of(items: dict[str, FigureItem], **fields: Any) -> FiguresFile:
    return replace(FiguresFile("source", 100.0, items), **fields)


def test_occurrences_count_figure_blocks_in_document_order() -> None:
    blocks = [
        Block(BlockKind.FIGURE, "", figure=B),
        Block(BlockKind.PARAGRAPH, "正文"),
        Block(BlockKind.FIGURE, "", figure=A),
        Block(BlockKind.FIGURE, "", figure=B),
        Block(BlockKind.FIGURE, ""),
    ]
    occurrences = figure_occurrences(blocks)
    assert list(occurrences) == [B, A]
    assert dict(occurrences) == {B: 2, A: 1}


# ---------------------------------------------------------------- 开始与续接


def test_new_round_reuses_matching_results_and_resets_the_rest() -> None:
    previous = figures_of(
        {
            A: described(),
            B: described(target="@other"),
            C: described(prompt_version=0),
            D: FigureItem(FigureStatus.FAILED, error="MODEL_CONTENT_FILTERED", attempts=1),
            "e" * 64: described(),  # 新的 blocks.json 里已经没有这张图
        }
    )
    decorative = FigureItem(FigureStatus.DECORATIVE, kind=DescriptionKind.DECORATIVE)
    previous = with_item(
        previous, "f" * 64, replace(decorative, target="@vision", prompt_version=1)
    )

    figures = start_round(
        previous, source="new", now=500.0, order=[A, B, C, D, "f" * 64], call=CALL, limit=10
    )

    assert (figures.source, figures.started_at, figures.finished) == ("new", 500.0, False)
    # 沿用的结果花费记 0：parse_report 里记的是这一轮的花费
    assert figures.items[A] == described(tokens_in=0, tokens_out=0, cost_cny=0.0, attempts=0)
    assert figures.items["f" * 64].status is FigureStatus.DECORATIVE
    assert [figures.items[d] for d in (B, C, D)] == [PENDING, PENDING, PENDING]
    assert list(figures.items) == [A, B, C, D, "f" * 64]


def test_figures_past_the_limit_are_skipped_in_document_order() -> None:
    figures = start_round(None, source="s", now=1.0, order=[C, A, B], call=CALL, limit=2)
    assert figures.items == {
        C: PENDING,
        A: PENDING,
        B: FigureItem(FigureStatus.SKIPPED, reason=SkipReason.OVER_LIMIT),
    }


def test_unfinished_round_with_the_same_source_is_resumed() -> None:
    previous = figures_of({A: described(), B: replace(PENDING, attempts=2)})
    resumed = start_round(previous, source="source", now=999.0, order=[A, B], call=CALL, limit=1)
    assert resumed is previous  # 原样续接：started_at、上限都不变


@pytest.mark.parametrize(
    ("fields", "order"),
    [({"finished": True}, [A, B]), ({}, [A, B, C])],
    ids=["finished", "missing-figure"],
)
def test_same_source_starts_over_when_finished_or_incomplete(
    fields: dict[str, object], order: list[str]
) -> None:
    previous = figures_of({A: described(), B: FigureItem(FigureStatus.TIMEOUT)}, **fields)
    figures = start_round(previous, source="source", now=999.0, order=order, call=CALL, limit=10)
    assert figures.started_at == 999.0
    assert figures.items[B] == PENDING
    assert figures.items[A].status is FigureStatus.DESCRIBED


def test_next_batch_takes_pending_in_order_up_to_the_size() -> None:
    items = {f"{n:064x}": PENDING for n in range(FIGURE_BATCH_SIZE + 2)}
    items[f"{0:064x}"] = described()
    figures = figures_of(items)
    batch = next_batch(figures)
    assert len(batch) == FIGURE_BATCH_SIZE
    assert batch[0] == f"{1:064x}"
    assert next_batch(figures, size=2) == [f"{1:064x}", f"{2:064x}"]
    assert has_pending(figures)
    assert not has_pending(figures_of({A: described()}))


# ---------------------------------------------------------------- 记录结果


def test_described_outcome_records_target_model_and_spend() -> None:
    retried = replace(PENDING, attempts=1, error="MODEL_RATE_LIMITED", cost_cny=0.001)
    outcome = Described(DescriptionKind.DIAGRAM, "流程", "1. 拟稿", "qwen-vl-max", 800, 200, 0.002)

    item = apply_outcome(retried, outcome, CALL)

    assert item.cost_cny == pytest.approx(0.003)  # 本轮里之前失败的花费累加上
    assert replace(item, cost_cny=0.0) == FigureItem(
        FigureStatus.DESCRIBED,
        kind=DescriptionKind.DIAGRAM,
        title="流程",
        content="1. 拟稿",
        target=CALL.target,
        model="qwen-vl-max",
        prompt_version=CALL.prompt_version,
        tokens_in=800,
        tokens_out=200,
        attempts=2,
    )


def test_decorative_outcome_drops_content() -> None:
    outcome = Described(DescriptionKind.DECORATIVE, "logo", "圆形图标", "m")
    item = apply_outcome(PENDING, outcome, CALL)
    assert (item.status, item.kind, item.title, item.content) == (
        FigureStatus.DECORATIVE,
        DescriptionKind.DECORATIVE,
        "logo",
        "",
    )


def test_retryable_failures_stay_pending_until_attempts_run_out() -> None:
    item = PENDING
    statuses = []
    for _ in range(MAX_FIGURE_ATTEMPTS):
        item = apply_outcome(item, Failed("MODEL_UPSTREAM_UNAVAILABLE", retryable=True), CALL)
        statuses.append((item.status, item.attempts))
    assert statuses == [
        (FigureStatus.PENDING, 1),
        (FigureStatus.PENDING, 2),
        (FigureStatus.FAILED, MAX_FIGURE_ATTEMPTS),
    ]
    assert item.error == "MODEL_UPSTREAM_UNAVAILABLE"


def test_other_failures_and_rejections_settle_at_once() -> None:
    failed = apply_outcome(PENDING, Failed("MODEL_CONTENT_FILTERED", cost_cny=0.001), CALL)
    assert (failed.status, failed.error, failed.attempts, failed.cost_cny) == (
        FigureStatus.FAILED,
        "MODEL_CONTENT_FILTERED",
        1,
        0.001,
    )
    rejected = apply_outcome(PENDING, Rejected("MODEL_ROUTE_DISABLED"), CALL)
    assert (rejected.status, rejected.reason, rejected.error) == (
        FigureStatus.SKIPPED,
        SkipReason.REJECTED,
        "MODEL_ROUTE_DISABLED",
    )


def test_settle_pending_only_touches_pending() -> None:
    figures = figures_of({A: described(), B: replace(PENDING, error="MODEL_RATE_LIMITED")})
    timeout = settle_pending(figures, FigureStatus.TIMEOUT)
    assert timeout.items[A] == described()
    assert (timeout.items[B].status, timeout.items[B].error) == (
        FigureStatus.TIMEOUT,
        "MODEL_RATE_LIMITED",
    )
    rejected = settle_pending(figures, FigureStatus.SKIPPED, reason=SkipReason.REJECTED, error="X")
    assert (rejected.items[B].reason, rejected.items[B].error) == (SkipReason.REJECTED, "X")
    assert mark_finished(figures).finished


def test_timeout_and_backoff() -> None:
    figures = figures_of({})
    assert not is_timed_out(figures, 100.0 + 1799.0, 1800)
    assert is_timed_out(figures, 100.0 + 1800.0, 1800)
    assert retry_countdown(1) == FIGURE_RETRY_BASE_SECONDS
    assert retry_countdown(2) == FIGURE_RETRY_BASE_SECONDS * 2


# ---------------------------------------------------------------- 汇总


def test_report_counts_occurrences_and_recomputes_figure_warnings() -> None:
    figures = figures_of(
        {
            A: described(),
            B: FigureItem(FigureStatus.FAILED, error="MODEL_CONTENT_FILTERED", cost_cny=0.001),
            C: FigureItem(FigureStatus.SKIPPED, reason=SkipReason.REJECTED, error="MODEL_X"),
            D: replace(described(model="qwen3-vl-plus"), status=FigureStatus.DECORATIVE),
        }
    )
    report: dict[str, Any] = {
        "plugin": "docx",
        "figures": {"found": 7, "content": 6, "filtered": {"small": 1}, "unreadable": {}},
        "warnings": ["ocr_skipped_pages:3", "figures_not_described:6", "figures_failed:9"],
    }

    result = figure_report(report, figures, {A: 2, B: 1, C: 1, D: 1})

    assert result["plugin"] == "docx"
    assert result["figures"] == {
        "found": 7,
        "content": 6,
        "filtered": {"small": 1},
        "unreadable": {},
        "described": 2,
        "decorative": 1,
        "failed": 1,
        "model": "qwen-vl-max,qwen3-vl-plus",
        "tokens_in": 1600,
        "tokens_out": 400,
        "cost_cny": 0.005,
    }
    assert result["warnings"] == [
        "ocr_skipped_pages:3",
        "figures_failed:1",
        "figures_rejected:MODEL_X",
        "figures_not_described:3",
    ]
    assert report["warnings"][1] == "figures_not_described:6"  # 不改入参


def test_report_without_parse_stats_counts_figure_blocks() -> None:
    figures = figures_of({A: FigureItem(FigureStatus.SKIPPED, reason=SkipReason.DISABLED)})
    result = figure_report({}, figures, {A: 3})
    assert result["figures"]["described"] == 0
    assert result["figures"]["model"] is None
    assert result["warnings"] == ["figures_not_described:3"]


# ---------------------------------------------------------------- 错误分类与回包


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (SovereigntyViolationError("越界"), Rejected("MODEL_DATA_SOVEREIGNTY_VIOLATION")),
        (
            AppError(status_code=404, code="MODEL_NOT_FOUND_OR_DISABLED", title="停用"),
            Rejected("MODEL_NOT_FOUND_OR_DISABLED"),
        ),
        (
            AppError(status_code=400, code="MODEL_ROUTE_DISABLED", title="停用"),
            Rejected("MODEL_ROUTE_DISABLED"),
        ),
        (
            AppError(status_code=400, code="MODEL_CAPABILITY_UNSUPPORTED", title="不能看图"),
            Rejected("MODEL_CAPABILITY_UNSUPPORTED"),
        ),
        # 模型已下线：每张图都一样，整轮按拒绝收尾，不逐张重试
        (UpstreamModelNotFoundError("没有"), Rejected("MODEL_UPSTREAM_MODEL_NOT_FOUND")),
        (ModelRateLimitedError("限流"), Failed("MODEL_RATE_LIMITED", retryable=True)),
        (
            ModelUpstreamUnavailableError("不可用", request_possibly_sent=True),
            Failed("MODEL_UPSTREAM_UNAVAILABLE", retryable=True),
        ),
        (
            ModelCredentialError("额度", exhausted=True),
            Failed("MODEL_CREDENTIAL_EXHAUSTED", retryable=True),
        ),
        (ModelGatewayError(), Failed("MODEL_GATEWAY_ERROR", retryable=True)),
        (ModelCredentialError("密钥无效"), Failed("MODEL_AUTH_INVALID")),
        (ContentFilteredError("拦截"), Failed("MODEL_CONTENT_FILTERED")),
        (ContextLengthExceededError("超长"), Failed("MODEL_CONTEXT_LENGTH_EXCEEDED")),
    ],
)
def test_classify_gateway_errors(error: AppError, expected: Failed | Rejected) -> None:
    assert classify_error(error) == expected


def test_response_outcome_parses_the_reply_and_keeps_the_spend() -> None:
    reply = '{"kind": "photo", "title": "机房", "content": "一排机柜。"}'
    response = chat_response(reply, model="qwen-vl-max", tokens_in=700, tokens_out=30, cost_cny=0.1)
    assert response_outcome(response) == Described(
        DescriptionKind.PHOTO, "机房", "一排机柜。", "qwen-vl-max", 700, 30, 0.1
    )
    decorative = chat_response('{"kind": "decorative", "title": "", "content": ""}')
    assert response_outcome(decorative) == Described(
        DescriptionKind.DECORATIVE, "", "", "fake-vision"
    )


def test_empty_reply_is_a_failure_with_its_spend() -> None:
    response = chat_response("  ", tokens_in=700, tokens_out=1, cost_cny=0.1)
    assert response_outcome(response) == Failed(
        EMPTY_OUTPUT, tokens_in=700, tokens_out=1, cost_cny=0.1
    )
