"""OCR 页上的图片（真实 PostgreSQL + 替身，knowledge-figures-v1.md 第 3.1 节 F4）。

扫描页上的图表区域从原文件对应页裁下来 → figure 阶段回放录制的模型回包 → 描述插在版面顺序的
原位置；单张图片文件整张识别、排在 OCR 文字前面；整份送 OCR 时图片统计改用 OCR 这边的，不重复计数；
上限按本地页已存的图 + 新裁的图合计；知识库没开图片理解时 OCR 结果和以前完全一样。
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.core.config import Settings
from app.core.storage import parsed_blocks_key, parsed_figure_key, parsed_ocr_key
from app.knowledge import task_names
from app.knowledge.enums import DocumentStage, DocumentStatus, ParseMode
from app.knowledge.ingest.chunk_stage import run_chunk_stage
from app.knowledge.ingest.embedding import run_embed_stage
from app.knowledge.ingest.figure_stage import run_figure_stage
from app.knowledge.ingest.figures.crops import FigureRegion, collect_crops
from app.knowledge.ingest.figures.images import normalize_image
from app.knowledge.ingest.ocr_merge import REGIONS_KEY
from app.knowledge.ingest.ocr_stage import run_ocr_poll_stage, run_ocr_submit_stage
from app.knowledge.ingest.parse_stage import run_parse_stage
from app.knowledge.ingest.parsing import Block, BlockKind, ParseLimits, load_blocks
from app.knowledge.tables import DocumentTable
from app.model_hub.domain import DocumentParseJobRequest, LayoutKind, ParsedLayoutBlock
from tests.helpers.knowledge_figure_support import (
    CHART_REPLY,
    SCREENSHOT_REPLY,
    VisionScript,
    create_figure_kb,
)
from tests.helpers.knowledge_ingest_support import (
    OCR_ROUTE,
    Factory,
    IngestHarness,
    create_kb,
    load_chunks,
    load_document,
    seed_upload,
)
from tests.helpers.knowledge_ocr_support import (
    ScriptedOcrHub,
    end_hold,
    ocr_harness,
    pdf_page_texts,
    sent_names,
)
from tests.helpers.knowledge_parsing_samples import PdfPicture, digest, figure_image, pdf_bytes

pytestmark = pytest.mark.integration

TEXT_ONE = "Product manual page one explains the setup steps."
PAGE_W, PAGE_H = 612, 792  # pdf_bytes 的页面（磅）
# pdf_bytes 把每页第一张图画在 x 72–272、离底边 100–250 磅处：上游按这个位置回图片区域
CHART_BOX = (72 / PAGE_W, (PAGE_H - 250) / PAGE_H, 272 / PAGE_W, (PAGE_H - 100) / PAGE_H)
CHART = PdfPicture(figure_image(color="crimson", fmt="JPEG"), 300, 200)
SHOT = PdfPicture(figure_image(color="steelblue", fmt="JPEG"), 300, 200)


def charted(request: DocumentParseJobRequest) -> tuple[ParsedLayoutBlock, ...]:
    """按页回显文本层；每页正文和图注之间有一处图片，区域就是 pdf_bytes 画图的位置。"""
    blocks: list[ParsedLayoutBlock] = []
    for index, text in enumerate(pdf_page_texts(request.file_bytes)):
        blocks += [
            ParsedLayoutBlock(index, LayoutKind.HEADER, "running header"),
            ParsedLayoutBlock(index, LayoutKind.TITLE, f"Title {text}", level=2),
            ParsedLayoutBlock(index, LayoutKind.TEXT, f"OCR body of {text} recognized."),
            ParsedLayoutBlock(index, LayoutKind.IMAGE, "", region=CHART_BOX),
            ParsedLayoutBlock(index, LayoutKind.CAPTION, f"Figure of {text}"),
        ]
    return tuple(blocks)


def scanned_image(request: DocumentParseJobRequest) -> tuple[ParsedLayoutBlock, ...]:
    """图片文件：上游把整张图也认成一处图片区域，这种文件不另裁。"""
    return (
        ParsedLayoutBlock(0, LayoutKind.IMAGE, "", region=(0.1, 0.1, 0.9, 0.9)),
        ParsedLayoutBlock(0, LayoutKind.TEXT, f"Image text from {request.filename}."),
    )


def crop_of(data: bytes, page: int) -> tuple[str, bytes]:
    """测试里独立再裁一次：(裁图的摘要, 送模型的字节)。和流水线得到同样的摘要，说明渲染参数固定。"""
    regions = [FigureRegion(0, page, CHART_BOX)]
    _, kept = collect_crops(data, regions, ParseLimits(figure_keep=1))
    [(value, png)] = kept.items()
    normalized = normalize_image(png, max_pixels=ParseLimits().figure_max_pixels)
    assert normalized is not None
    return value, normalized.data


def sent(raw: bytes) -> bytes:
    normalized = normalize_image(raw, max_pixels=ParseLimits().figure_max_pixels)
    assert normalized is not None
    return normalized.data


async def document(factory: Factory, document_id: uuid.UUID) -> DocumentTable:
    row = await load_document(factory, document_id)
    assert row is not None
    return row


def stored_blocks(harness: IngestHarness, document_id: uuid.UUID) -> tuple[Block, ...]:
    doc, _ = load_blocks(harness.storage.objects[parsed_blocks_key(str(document_id))].data)
    return doc.blocks


def figure_keys(harness: IngestHarness, document_id: uuid.UUID) -> list[str]:
    prefix = f"parsed/{document_id}/figures/"
    return sorted(key for key in harness.storage.objects if key.startswith(prefix))


def figure_warnings(row: DocumentTable) -> list[str]:
    return [code for code in row.parse_report["warnings"] if code.startswith("figures_")]


def stats(found: int, content: int, **extra: Any) -> dict[str, Any]:
    return {"found": found, "content": content, "filtered": {}, "unreadable": {}, **extra}


async def through_ocr(
    harness: IngestHarness, data: bytes, kb_id: uuid.UUID, *, name: str = "report.pdf"
) -> uuid.UUID:
    """上传 → 解析 → 提交 OCR → 轮询到完成，停在合并之后。"""
    _, document_id = await seed_upload(harness, data, kb_id=kb_id, name=name)
    await run_parse_stage(harness.ctx, document_id)
    assert sent_names(harness) == [task_names.OCR_SUBMIT_DOCUMENT]
    await run_ocr_submit_stage(harness.ctx, document_id)
    assert sent_names(harness) == [task_names.OCR_POLL_DOCUMENT]
    await end_hold(harness, document_id)
    await run_ocr_poll_stage(harness.ctx, document_id)
    return document_id


async def to_ready(harness: IngestHarness, document_id: uuid.UUID) -> str:
    """figure → chunk → embed，返回分块拼起来的正文。"""
    await run_figure_stage(harness.ctx, document_id)
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]
    await run_chunk_stage(harness.ctx, document_id)
    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.status == DocumentStatus.READY.value
    return "\n".join(chunk.content for chunk in await load_chunks(harness.factory, document_id))


# ---------------------------------------------------------------- 扫描页上的图表


async def test_scanned_page_chart_is_cropped_and_described_in_place(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    data = pdf_bytes([TEXT_ONE, "alpha"], pictures={1: [CHART]})
    chart, chart_sent = crop_of(data, 2)
    script = VisionScript({chart_sent: [CHART_REPLY]})
    hub = ScriptedOcrHub(ocr_handler=charted, chat_handler=script)
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub)
    kb_id = await create_figure_kb(harness, ocr_model_or_route=OCR_ROUTE)

    document_id = await through_ocr(harness, data, kb_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.FIGURE.value
    assert sent_names(harness) == [task_names.DESCRIBE_FIGURES]
    page_two = [(b.kind, b.figure) for b in stored_blocks(harness, document_id) if b.page == 2]
    assert page_two == [
        (BlockKind.HEADING, None),
        (BlockKind.PARAGRAPH, None),
        (BlockKind.FIGURE, chart),  # 版面顺序：正文之后、图注之前
        (BlockKind.CAPTION, None),
    ]
    assert figure_keys(harness, document_id) == [parsed_figure_key(str(document_id), chart)]
    assert row.parse_report["figures"] == stats(1, 1)
    assert figure_warnings(row) == []  # 「未识别」留给 figure 阶段按结果算

    text = await to_ready(harness, document_id)
    assert len(hub.chat_calls) == 1
    assert "| 2024 | 约 19 |" in text
    body, described = (
        text.index("OCR body of alpha recognized."),
        text.index("[图表] 2022–2025 年营收(Figure of alpha"),
    )
    assert body < described  # 图注并进标题行的括号里，描述在正文之后
    row = await document(harness.factory, document_id)
    assert row.parse_report["figures"]["described"] == 1
    assert figure_warnings(row) == []


async def test_disabled_kb_keeps_ocr_result_unchanged(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    data = pdf_bytes([TEXT_ONE, "alpha"], pictures={0: [SHOT], 1: [CHART]})
    harness = ocr_harness(
        test_settings, pg_session_factory, hub=ScriptedOcrHub(ocr_handler=charted)
    )
    kb_id = await create_kb(harness, ocr_model_or_route=OCR_ROUTE)  # 默认 figure_mode=off

    document_id = await through_ocr(harness, data, kb_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]
    assert [(b.kind, b.text, b.page) for b in stored_blocks(harness, document_id)] == [
        (BlockKind.PARAGRAPH, TEXT_ONE, 1),
        (BlockKind.HEADING, "Title alpha", 2),
        (BlockKind.PARAGRAPH, "OCR body of alpha recognized.", 2),
        (BlockKind.CAPTION, "Figure of alpha", 2),
    ]
    assert figure_keys(harness, document_id) == []
    # 统计和告警仍是解析阶段的：只数到本地页上那张，OCR 页上的图不并进来
    assert row.parse_report["figures"] == stats(1, 1)
    assert figure_warnings(row) == ["figures_not_described:1"]
    # 区域照样记在作业结果里（合并时才按知识库设置决定裁不裁），位置是作业内的块序号
    ocr_result = load_blocks(harness.storage.objects[parsed_ocr_key(str(document_id), 0)].data)
    assert ocr_result[1][REGIONS_KEY] == [{"i": 2, "p": 2, "r": list(CHART_BOX)}]


async def test_ocr_mode_counts_figures_from_ocr_only(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    """整份送 OCR：本地在文字页上数到的图都在被替换的页上，改用 OCR 这边的统计，不重复计数。"""
    data = pdf_bytes([TEXT_ONE], pictures={0: [SHOT]})
    shot, shot_sent = crop_of(data, 1)
    script = VisionScript({shot_sent: [SCREENSHOT_REPLY]})
    hub = ScriptedOcrHub(ocr_handler=charted, chat_handler=script)
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub)
    kb_id = await create_figure_kb(
        harness, ocr_model_or_route=OCR_ROUTE, parse_mode=ParseMode.OCR.value
    )

    document_id = await through_ocr(harness, data, kb_id)
    row = await document(harness.factory, document_id)
    assert row.parse_report["ocr_whole_file"] is True
    assert row.stage == DocumentStage.FIGURE.value
    assert sent_names(harness) == [task_names.DESCRIBE_FIGURES]
    figures = [b.figure for b in stored_blocks(harness, document_id) if b.kind is BlockKind.FIGURE]
    assert figures == [shot]  # 裁的是渲染页，不是本地取出的原图
    assert row.parse_report["figures"] == stats(1, 1)
    assert figure_warnings(row) == []
    text = await to_ready(harness, document_id)
    assert "[图] 下载目录的文件列表(Figure of" in text


async def test_limit_counts_local_and_cropped_figures_together(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    data = pdf_bytes([TEXT_ONE, "alpha"], pictures={0: [SHOT], 1: [CHART]})
    script = VisionScript({sent(SHOT.data): [SCREENSHOT_REPLY]})
    hub = ScriptedOcrHub(ocr_handler=charted, chat_handler=script)
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub)
    kb_id = await create_figure_kb(harness, ocr_model_or_route=OCR_ROUTE, figure_max_per_document=1)

    document_id = await through_ocr(harness, data, kb_id)
    row = await document(harness.factory, document_id)
    assert sent_names(harness) == [task_names.DESCRIBE_FIGURES]
    local = digest(SHOT.data)
    figures = [(b.figure, b.page) for b in stored_blocks(harness, document_id) if b.figure]
    assert figures == [(local, 1)]  # 名额被本地页的图占了：裁的图不存、不放块
    assert figure_keys(harness, document_id) == [parsed_figure_key(str(document_id), local)]
    assert row.parse_report["figures"] == stats(2, 2)  # 仍计入「有内容」
    assert figure_warnings(row) == []

    await to_ready(harness, document_id)
    row = await document(harness.factory, document_id)
    assert figure_warnings(row) == ["figures_not_described:1"]


# ---------------------------------------------------------------- 单张图片文件


async def test_image_file_is_one_figure_before_ocr_text(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    picture = figure_image(color="seagreen")
    script = VisionScript({sent(picture): [SCREENSHOT_REPLY]})
    hub = ScriptedOcrHub(ocr_handler=scanned_image, chat_handler=script)
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub)
    kb_id = await create_figure_kb(harness, ocr_model_or_route=OCR_ROUTE)

    document_id = await through_ocr(harness, picture, kb_id, name="截图.png")
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.FIGURE.value
    assert sent_names(harness) == [task_names.DESCRIBE_FIGURES]
    assert [(b.kind, b.page, b.figure) for b in stored_blocks(harness, document_id)] == [
        (BlockKind.FIGURE, 1, digest(picture)),
        (BlockKind.PARAGRAPH, 1, None),
    ]
    # 整张图只存一份；上游认出的图片区域不另裁
    assert figure_keys(harness, document_id) == [
        parsed_figure_key(str(document_id), digest(picture))
    ]
    assert row.parse_report["figures"] == stats(1, 1)

    text = await to_ready(harness, document_id)
    described, ocr_text = text.index("[图] 下载目录的文件列表"), text.index("Image text from")
    assert described < ocr_text
