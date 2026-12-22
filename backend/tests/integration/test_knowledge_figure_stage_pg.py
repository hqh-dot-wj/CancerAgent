"""图片理解阶段（真实 PostgreSQL + 替身，knowledge-figures-v1.md 第 5、8 节）。

直接放好 blocks.json v2 和处理好的图片、把文档置于 figure 阶段，跑阶段函数，看 figures.json、
parse_report、推进与投递。模型回包是录制样式的固定字符串（截图、流程图、图表各一条）。

覆盖：正常描述并插回分块、可重试后成功、重试用完记 failed 文档仍进分块、网关拒绝、
超过每份上限、一批做不完重新投递、总时长超时、重新解析沿用旧描述、图片理解关着。
"""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest

from app.core.config import Settings
from app.core.errors import AppError
from app.core.storage import parsed_figure_key
from app.knowledge import task_names
from app.knowledge.bases_service import restart_values
from app.knowledge.enums import DocumentStage, DocumentStatus, FigureMode
from app.knowledge.ingest.chunk_stage import run_chunk_stage
from app.knowledge.ingest.figure_stage import REDELIVER_SLACK_SECONDS, run_figure_stage
from app.knowledge.ingest.figures.outcome import IMAGE_MISSING
from app.knowledge.ingest.figures.plan import (
    FIGURE_BATCH_SIZE,
    MAX_FIGURE_ATTEMPTS,
    retry_countdown,
)
from app.knowledge.ingest.figures.prompt import (
    FIGURE_MAX_OUTPUT_TOKENS,
    FIGURE_PROMPT_VERSION,
)
from app.knowledge.ingest.figures.state import DescriptionKind, FigureStatus, SkipReason
from app.knowledge.ingest.parsing import Block, BlockKind
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.model_hub.domain import (
    ContentFilteredError,
    DataResidency,
    ModelRateLimitedError,
    ModelUpstreamUnavailableError,
    SovereigntyViolationError,
    UsagePurpose,
)
from tests.helpers.knowledge_figure_support import (
    CHART_REPLY,
    COST_CNY,
    DIAGRAM_REPLY,
    SCREENSHOT_REPLY,
    TOKENS_IN,
    TOKENS_OUT,
    UPSTREAM_SECRET,
    VISION_MODEL,
    VISION_ROUTE,
    VisionScript,
    calls_for,
    create_figure_kb,
    figure_block,
    figure_harness,
    figure_image,
    figures_stats,
    image_of,
    image_parts,
    put_figures,
    raw_figures,
    seed_figure_document,
    store_parsed_blocks,
    stored_figures,
    user_text_of,
)
from tests.helpers.knowledge_ingest_support import (
    Factory,
    IngestHarness,
    load_chunks,
    load_document,
    update_rows,
)
from tests.helpers.knowledge_ocr_support import end_hold, sent_names
from tests.helpers.knowledge_seed import SEED_OWNER_ID

pytestmark = pytest.mark.integration

SHOT_DIGEST, SHOT = figure_image("下载目录截图")
FLOW_DIGEST, FLOW = figure_image("发文流程图", jpeg=True)
CHART_DIGEST, CHART = figure_image("营收图表")
IMAGES = {SHOT_DIGEST: SHOT, FLOW_DIGEST: FLOW, CHART_DIGEST: CHART}
OCCURRENCES = 4  # 流程图出现两处
NOT_DESCRIBED = "figures_not_described"


def manual_blocks() -> list[Block]:
    return [
        Block(BlockKind.HEADING, "发文操作手册", level=1),
        Block(BlockKind.PARAGRAPH, "下载的附件都放在草稿箱旁边的下载目录里。"),
        figure_block(SHOT_DIGEST),
        Block(BlockKind.CAPTION, "图 1 下载目录"),
        Block(BlockKind.HEADING, "发文流程", level=2),
        Block(BlockKind.PARAGRAPH, "公文从拟稿到分发要经过四步，每一步都要留痕。"),
        figure_block(FLOW_DIGEST),
        Block(BlockKind.PARAGRAPH, "各单位按这个流程办理公文。"),
        Block(BlockKind.HEADING, "经营情况", level=2),
        Block(BlockKind.PARAGRAPH, "近四年的营收见下图。"),
        figure_block(CHART_DIGEST),
        Block(BlockKind.CAPTION, "图 3 历年营收"),
        Block(BlockKind.HEADING, "附录", level=2),
        figure_block(FLOW_DIGEST),
    ]


def recorded() -> VisionScript:
    return VisionScript({SHOT: [SCREENSHOT_REPLY], FLOW: [DIAGRAM_REPLY], CHART: [CHART_REPLY]})


async def document(factory: Factory, document_id: uuid.UUID) -> DocumentTable:
    row = await load_document(factory, document_id)
    assert row is not None
    return row


async def seed_manual(harness: IngestHarness, **kb_fields: object) -> uuid.UUID:
    kb_id = await create_figure_kb(harness, **kb_fields)
    return await seed_figure_document(harness, manual_blocks(), IMAGES, kb_id=kb_id)


def own_warnings(row: DocumentTable) -> list[str]:
    return [code for code in row.parse_report["warnings"] if code.startswith("figures_")]


async def reparse(harness: IngestHarness, document_id: uuid.UUID) -> None:
    """模拟重新解析：文档回到 figure 阶段（blocks.json 由调用方决定换不换）。"""
    values = restart_values(DocumentStage.FIGURE)
    await update_rows(harness.factory, DocumentTable, [document_id], **values)


# ---------------------------------------------------------------- 正常描述


async def test_describes_recorded_figures_and_inserts_them_into_chunks(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    harness = figure_harness(test_settings, pg_session_factory, recorded())
    document_id = await seed_manual(harness)

    await run_figure_stage(harness.ctx, document_id)

    hub = harness.hub
    assert len(hub.chat_calls) == len(IMAGES)  # 同一张图出现两处，只描述一次
    requests = {image_of(request): request for request in hub.chat_calls}
    shot_request = requests[SHOT]
    assert shot_request.model_or_route == VISION_ROUTE
    assert shot_request.temperature == 0
    assert shot_request.max_output_tokens == FIGURE_MAX_OUTPUT_TOKENS
    assert shot_request.response_format.kind == "json_object"
    assert shot_request.attribution.user_id == SEED_OWNER_ID
    assert shot_request.attribution.max_data_residency is DataResidency.DOMESTIC
    assert shot_request.attribution.purpose is UsagePurpose.FIGURE_DESCRIBE
    assert shot_request.attribution.document_id == str(document_id)
    assert shot_request.attribution.kb_id is not None
    assert image_parts(shot_request)[0].mime_type == "image/png"
    assert image_parts(requests[FLOW])[0].mime_type == "image/jpeg"
    context = user_text_of(shot_request)
    for expected in ("发文操作手册", "图 1 下载目录", "草稿箱旁边的下载目录"):
        assert expected in context
    assert "图 3 历年营收" in user_text_of(requests[CHART])

    figures = stored_figures(harness, document_id)
    assert figures.finished
    shot, flow, chart = (figures.items[d] for d in (SHOT_DIGEST, FLOW_DIGEST, CHART_DIGEST))
    assert (shot.status, shot.kind, shot.title) == (
        FigureStatus.DESCRIBED,
        DescriptionKind.TEXT,
        "下载目录的文件列表",
    )
    assert "| 对标账号清单.xlsx | 2026-11-28 | 48 KB |" in shot.content
    assert (shot.target, shot.model, shot.prompt_version) == (
        VISION_ROUTE,
        VISION_MODEL,
        FIGURE_PROMPT_VERSION,
    )
    assert (shot.tokens_in, shot.tokens_out, shot.attempts) == (TOKENS_IN, TOKENS_OUT, 1)
    assert (flow.kind, chart.kind) == (DescriptionKind.DIAGRAM, DescriptionKind.CHART)
    assert chart.content.startswith("| 年份 | 营收（亿元） |")  # 代码块外壳已去掉

    row = await document(harness.factory, document_id)
    assert (row.status, row.stage) == (DocumentStatus.PROCESSING.value, DocumentStage.CHUNK.value)
    assert (row.lease_token, row.attempts, row.error_code) == (None, 0, None)
    stats = row.parse_report["figures"]
    assert (stats["found"], stats["content"]) == (OCCURRENCES, OCCURRENCES)
    assert (stats["described"], stats["decorative"], stats["failed"]) == (OCCURRENCES, 0, 0)
    assert stats["model"] == VISION_MODEL
    assert (stats["tokens_in"], stats["tokens_out"]) == (3 * TOKENS_IN, 3 * TOKENS_OUT)
    assert stats["cost_cny"] == pytest.approx(3 * COST_CNY)
    assert own_warnings(row) == []
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]

    await run_chunk_stage(harness.ctx, document_id)
    text = "\n".join(chunk.content for chunk in await load_chunks(harness.factory, document_id))
    # 三类描述都进了检索块，而且在原来的位置：截图、流程图、图表依次出现
    positions = [
        text.index(title) for title in ("下载目录的文件列表", "公文发文流程", "营收逐年增长")
    ]
    assert positions == sorted(positions)
    assert "| 季度报告.pdf |" in text
    assert "figure:" not in text


async def test_decorative_figure_is_dropped_and_counted(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    script = recorded()
    script.replies[CHART] = ['{"kind": "decorative", "title": "公司 logo", "content": "logo"}']
    harness = figure_harness(test_settings, pg_session_factory, script)
    document_id = await seed_manual(harness)
    await run_figure_stage(harness.ctx, document_id)

    chart = stored_figures(harness, document_id).items[CHART_DIGEST]
    assert (chart.status, chart.kind, chart.content) == (
        FigureStatus.DECORATIVE,
        DescriptionKind.DECORATIVE,
        "",
    )
    row = await document(harness.factory, document_id)
    stats = row.parse_report["figures"]
    assert (stats["described"], stats["decorative"]) == (OCCURRENCES - 1, 1)
    assert own_warnings(row) == []


# ---------------------------------------------------------------- 失败与重试


async def test_retryable_error_backs_off_then_succeeds(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    script = recorded()
    limited = ModelRateLimitedError("限流", upstream_detail=UPSTREAM_SECRET)
    script.replies[SHOT] = [limited, SCREENSHOT_REPLY]
    harness = figure_harness(test_settings, pg_session_factory, script)
    document_id = await seed_manual(harness)

    await run_figure_stage(harness.ctx, document_id)
    figures = stored_figures(harness, document_id)
    shot = figures.items[SHOT_DIGEST]
    assert (shot.status, shot.attempts, shot.error) == (
        FigureStatus.PENDING,
        1,
        "MODEL_RATE_LIMITED",
    )
    assert figures.items[FLOW_DIGEST].status is FigureStatus.DESCRIBED
    assert not figures.finished
    row = await document(harness.factory, document_id)
    assert (row.stage, row.lease_token, row.attempts) == (DocumentStage.FIGURE.value, None, 0)
    assert row.lease_until is not None  # 退避期内租约保留，巡检不补投
    [task] = harness.queue.take()
    assert (task.name, task.args) == (task_names.DESCRIBE_FIGURES, (str(document_id),))
    assert task.countdown == retry_countdown(1) + REDELIVER_SLACK_SECONDS

    await end_hold(harness, document_id)
    await run_figure_stage(harness.ctx, document_id)
    assert calls_for(harness.hub, SHOT) == 2
    assert len(harness.hub.chat_calls) == len(IMAGES) + 1  # 已描述的图不再调
    shot = stored_figures(harness, document_id).items[SHOT_DIGEST]
    assert (shot.status, shot.attempts, shot.error) == (FigureStatus.DESCRIBED, 2, None)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert row.parse_report["figures"]["described"] == OCCURRENCES
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]


async def test_exhausted_retries_and_other_errors_fail_figures_not_document(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    script = recorded()
    unavailable = ModelUpstreamUnavailableError(
        "上游不可用", upstream_detail=UPSTREAM_SECRET, request_possibly_sent=True
    )
    script.replies[SHOT] = [unavailable]
    script.replies[CHART] = [ContentFilteredError(UPSTREAM_SECRET)]
    harness = figure_harness(test_settings, pg_session_factory, script)
    kb_id = await create_figure_kb(harness)
    images = {SHOT_DIGEST: SHOT, CHART_DIGEST: CHART}  # 流程图的图片不在对象存储里
    document_id = await seed_figure_document(harness, manual_blocks(), images, kb_id=kb_id)

    for _ in range(MAX_FIGURE_ATTEMPTS - 1):
        await run_figure_stage(harness.ctx, document_id)
        assert sent_names(harness) == [task_names.DESCRIBE_FIGURES]
        await end_hold(harness, document_id)
    await run_figure_stage(harness.ctx, document_id)

    hub = harness.hub
    assert (calls_for(hub, SHOT), calls_for(hub, CHART), calls_for(hub, FLOW)) == (
        MAX_FIGURE_ATTEMPTS,
        1,
        0,
    )
    items = stored_figures(harness, document_id).items
    observed = {d: (item.status, item.error, item.attempts) for d, item in items.items()}
    assert observed == {
        SHOT_DIGEST: (FigureStatus.FAILED, "MODEL_UPSTREAM_UNAVAILABLE", MAX_FIGURE_ATTEMPTS),
        FLOW_DIGEST: (FigureStatus.FAILED, IMAGE_MISSING, 1),
        CHART_DIGEST: (FigureStatus.FAILED, "MODEL_CONTENT_FILTERED", 1),
    }
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage) == (DocumentStatus.PROCESSING.value, DocumentStage.CHUNK.value)
    assert row.error_code is None
    stats = row.parse_report["figures"]
    assert (stats["described"], stats["failed"]) == (0, OCCURRENCES)
    assert own_warnings(row) == [
        f"figures_failed:{OCCURRENCES}",
        f"{NOT_DESCRIBED}:{OCCURRENCES}",
    ]
    assert UPSTREAM_SECRET not in str(row.parse_report)
    assert UPSTREAM_SECRET not in raw_figures(harness, document_id)
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (SovereigntyViolationError(UPSTREAM_SECRET), "MODEL_DATA_SOVEREIGNTY_VIOLATION"),
        (
            AppError(
                status_code=404,
                code="MODEL_NOT_FOUND_OR_DISABLED",
                title="目标模型不存在或已停用",
                detail=UPSTREAM_SECRET,
            ),
            "MODEL_NOT_FOUND_OR_DISABLED",
        ),
    ],
)
async def test_gateway_rejection_skips_the_rest_of_the_round(
    test_settings: Settings, pg_session_factory: Factory, error: Exception, code: str
) -> None:
    script = VisionScript({SHOT: [error], FLOW: [error], CHART: [error]})
    harness = figure_harness(
        test_settings, pg_session_factory, script, knowledge_figure_concurrency=1
    )
    document_id = await seed_manual(harness)

    await run_figure_stage(harness.ctx, document_id)

    assert len(harness.hub.chat_calls) == 1  # 第一张被拒，剩下的不再调
    items = stored_figures(harness, document_id).items.values()
    assert {(item.status, item.reason, item.error) for item in items} == {
        (FigureStatus.SKIPPED, SkipReason.REJECTED, code)
    }
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert row.parse_report["figures"]["described"] == 0
    assert own_warnings(row) == [f"figures_rejected:{code}", f"{NOT_DESCRIBED}:{OCCURRENCES}"]
    assert UPSTREAM_SECRET not in str(row.parse_report)
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]


# ---------------------------------------------------------------- 数量上限、分批、总时长


async def test_figures_over_the_per_document_limit_are_skipped(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    harness = figure_harness(test_settings, pg_session_factory, recorded())
    document_id = await seed_manual(harness, figure_max_per_document=2)

    await run_figure_stage(harness.ctx, document_id)

    assert calls_for(harness.hub, CHART) == 0
    assert len(harness.hub.chat_calls) == 2
    chart = stored_figures(harness, document_id).items[CHART_DIGEST]
    assert (chart.status, chart.reason) == (FigureStatus.SKIPPED, SkipReason.OVER_LIMIT)
    row = await document(harness.factory, document_id)
    assert row.parse_report["figures"]["described"] == OCCURRENCES - 1
    assert own_warnings(row) == [f"{NOT_DESCRIBED}:1"]


async def test_more_figures_than_one_batch_redeliver_without_backoff(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    total = FIGURE_BATCH_SIZE + 1
    images = dict(figure_image(f"第 {n} 张") for n in range(total))
    blocks = [Block(BlockKind.PARAGRAPH, "截图一览。")]
    blocks += [figure_block(digest) for digest in images]
    harness = figure_harness(
        test_settings, pg_session_factory, VisionScript(default=SCREENSHOT_REPLY)
    )
    kb_id = await create_figure_kb(harness)
    document_id = await seed_figure_document(harness, blocks, images, kb_id=kb_id)

    await run_figure_stage(harness.ctx, document_id)
    assert len(harness.hub.chat_calls) == FIGURE_BATCH_SIZE
    row = await document(harness.factory, document_id)
    assert (row.stage, row.lease_token, row.lease_until) == (DocumentStage.FIGURE.value, None, None)
    [task] = harness.queue.take()
    assert (task.name, task.countdown) == (task_names.DESCRIBE_FIGURES, None)

    await run_figure_stage(harness.ctx, document_id)
    assert len(harness.hub.chat_calls) == total
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert row.parse_report["figures"]["described"] == total


async def test_round_over_the_total_timeout_marks_the_rest_timeout(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    script = recorded()
    script.replies[SHOT] = [ModelRateLimitedError("限流")]
    harness = figure_harness(test_settings, pg_session_factory, script)
    document_id = await seed_manual(harness)
    await run_figure_stage(harness.ctx, document_id)
    assert sent_names(harness) == [task_names.DESCRIBE_FIGURES]

    # 这一轮早就开始了：把 started_at 拨回到总时长之前
    figures = stored_figures(harness, document_id)
    timeout = test_settings.knowledge_figure_timeout_seconds
    put_figures(harness, document_id, replace(figures, started_at=figures.started_at - timeout))
    await end_hold(harness, document_id)
    await run_figure_stage(harness.ctx, document_id)

    assert calls_for(harness.hub, SHOT) == 1  # 超时后不再调用
    shot = stored_figures(harness, document_id).items[SHOT_DIGEST]
    assert (shot.status, shot.error) == (FigureStatus.TIMEOUT, "MODEL_RATE_LIMITED")
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert own_warnings(row) == [f"{NOT_DESCRIBED}:1"]
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]


# ---------------------------------------------------------------- 重新解析与关着


async def test_reparse_reuses_descriptions_and_retries_failures(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    script = recorded()
    script.replies[CHART] = [ContentFilteredError("拦截"), CHART_REPLY]
    harness = figure_harness(test_settings, pg_session_factory, script)
    document_id = await seed_manual(harness)
    await run_figure_stage(harness.ctx, document_id)
    first = stored_figures(harness, document_id)
    assert first.items[CHART_DIGEST].status is FigureStatus.FAILED
    harness.queue.take()

    # 重新解析出的 blocks.json 一模一样：上一轮已收尾，开始新的一轮，只重调失败的
    await reparse(harness, document_id)
    await run_figure_stage(harness.ctx, document_id)
    assert len(harness.hub.chat_calls) == len(IMAGES) + 1
    assert calls_for(harness.hub, CHART) == 2
    second = stored_figures(harness, document_id)
    assert second.started_at > first.started_at  # 新的一轮重新计时
    shot = second.items[SHOT_DIGEST]
    assert (shot.status, shot.content) == (FigureStatus.DESCRIBED, first.items[SHOT_DIGEST].content)
    assert (shot.tokens_in, shot.cost_cny) == (0, 0.0)  # 沿用的不算这一轮的花费
    row = await document(harness.factory, document_id)
    stats = row.parse_report["figures"]
    assert (stats["described"], stats["failed"]) == (OCCURRENCES, 0)
    assert stats["cost_cny"] == pytest.approx(COST_CNY)
    assert own_warnings(row) == []
    harness.queue.take()

    # 文档多了一张图：只为新图调模型
    new_digest, new_image = figure_image("新增截图")
    script.replies[new_image] = [SCREENSHOT_REPLY]
    harness.storage.upload(parsed_figure_key(str(document_id), new_digest), new_image)
    report = {**row.parse_report, "figures": figures_stats(OCCURRENCES + 1)}
    await update_rows(harness.factory, DocumentTable, [document_id], parse_report=report)
    store_parsed_blocks(harness, document_id, [*manual_blocks(), figure_block(new_digest)], report)
    await reparse(harness, document_id)
    await run_figure_stage(harness.ctx, document_id)
    assert len(harness.hub.chat_calls) == len(IMAGES) + 2
    assert calls_for(harness.hub, new_image) == 1
    harness.queue.take()

    # 换了图片理解模型：全部重新描述
    kb_id = row.kb_id
    other_route = "@vision-2"
    await update_rows(
        harness.factory, KnowledgeBaseTable, [kb_id], figure_model_or_route=other_route
    )
    await reparse(harness, document_id)
    await run_figure_stage(harness.ctx, document_id)
    assert len(harness.hub.chat_calls) == len(IMAGES) * 2 + 2 + 1
    assert {request.model_or_route for request in harness.hub.chat_calls[-4:]} == {other_route}
    items = stored_figures(harness, document_id).items.values()
    assert {item.target for item in items} == {other_route}
    harness.queue.take()

    # 关掉图片理解再重新解析：不再调用，也不沿用旧描述
    calls_before = len(harness.hub.chat_calls)
    await update_rows(
        harness.factory, KnowledgeBaseTable, [kb_id], figure_mode=FigureMode.OFF.value
    )
    await reparse(harness, document_id)
    await run_figure_stage(harness.ctx, document_id)
    assert len(harness.hub.chat_calls) == calls_before
    items = stored_figures(harness, document_id).items.values()
    assert {item.reason for item in items} == {SkipReason.DISABLED}
    row = await document(harness.factory, document_id)
    assert row.parse_report["figures"]["described"] == 0


@pytest.mark.parametrize(
    "kb_fields",
    [{"figure_mode": FigureMode.OFF.value}, {"figure_model_or_route": None}],
    ids=["mode-off", "no-model"],
)
async def test_disabled_figures_are_skipped_without_calls(
    test_settings: Settings, pg_session_factory: Factory, kb_fields: dict[str, object]
) -> None:
    harness = figure_harness(test_settings, pg_session_factory, recorded())
    document_id = await seed_manual(harness, **kb_fields)

    await run_figure_stage(harness.ctx, document_id)

    assert harness.hub.chat_calls == []
    figures = stored_figures(harness, document_id)
    assert figures.finished
    assert {(item.status, item.reason) for item in figures.items.values()} == {
        (FigureStatus.SKIPPED, SkipReason.DISABLED)
    }
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert row.parse_report["figures"]["described"] == 0
    assert own_warnings(row) == [f"{NOT_DESCRIBED}:{OCCURRENCES}"]
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]
