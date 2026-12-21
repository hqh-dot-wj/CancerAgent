"""从上传到就绪的图片理解（真实 PostgreSQL + 替身，knowledge-figures-v1.md 第 1、3.3、6 节）。

上传原文件，知识库开了图片理解：解析时把要识别的图处理好存进对象存储、在原位置放 FIGURE 块
→（OCR）→ figure 阶段回放录制的模型回包 → 分块时描述插回原位 → 向量化，文档就绪。
分阶段的细节（重试、拒绝、超时、沿用）见 test_knowledge_figure_stage_pg.py。
"""

from __future__ import annotations

import uuid

import pytest

from app.core.config import Settings
from app.core.storage import parsed_blocks_key, parsed_figure_key, parsed_markdown_key
from app.knowledge import task_names
from app.knowledge.enums import DocumentStage, DocumentStatus
from app.knowledge.ingest.chunk_stage import run_chunk_stage
from app.knowledge.ingest.embedding import run_embed_stage
from app.knowledge.ingest.figure_stage import run_figure_stage
from app.knowledge.ingest.figures.images import JPEG_MIME, normalize_image, sniff_mime
from app.knowledge.ingest.ocr_stage import run_ocr_poll_stage, run_ocr_submit_stage
from app.knowledge.ingest.parse_stage import run_parse_stage
from app.knowledge.ingest.parsing import Block, BlockKind, load_blocks
from app.knowledge.tables import DocumentTable
from app.model_hub.domain import ContentFilteredError
from tests.helpers.knowledge_figure_support import (
    CHART_REPLY,
    DIAGRAM_REPLY,
    SCREENSHOT_REPLY,
    VISION_MODEL,
    VisionScript,
    create_figure_kb,
    figure_harness,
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
    echo_pdf_pages,
    end_hold,
    ocr_harness,
    sent_names,
)
from tests.helpers.knowledge_parsing_samples import PdfPicture, data_uri, digest, pdf_bytes
from tests.helpers.knowledge_parsing_samples import figure_image as drawn_image

pytestmark = pytest.mark.integration

SHOT = drawn_image(color="steelblue")
FLOW = drawn_image(color="seagreen")
CHART = drawn_image(color="crimson")
BLOCKED = drawn_image(color="purple")
BODY = "公文从拟稿到分发要经过四步，每一步都要留痕，办理人要在系统里逐项确认。" * 4
FOUND = 5  # 流程图出现两处


def manual() -> bytes:
    """公众号另存的 md 那样把图内嵌成 base64；流程图在正文和附录各出现一次。"""
    shot, flow, chart, blocked = (
        f"![]({data_uri(image)})" for image in (SHOT, FLOW, CHART, BLOCKED)
    )
    return (
        f"# 发文操作手册\n\n{BODY}\n\n{shot}\n\n"
        f"## 发文流程\n\n{BODY}\n\n{flow}\n\n"
        f"## 经营情况\n\n{BODY}\n\n{chart}\n\n{blocked}\n\n"
        f"## 附录\n\n{BODY}\n\n{flow}\n"
    ).encode()


def sent(settings: Settings, raw: bytes) -> bytes:
    """送模型的是解析阶段处理过的图（转正、去元数据、重新编码），不是原始字节。"""
    normalized = normalize_image(raw, max_pixels=settings.knowledge_figure_max_pixels)
    assert normalized is not None
    return normalized.data


def recorded(settings: Settings) -> VisionScript:
    replies: dict[bytes, list[str | Exception]] = {
        sent(settings, SHOT): [SCREENSHOT_REPLY],
        sent(settings, FLOW): [DIAGRAM_REPLY],
        sent(settings, CHART): [CHART_REPLY],
        sent(settings, BLOCKED): [ContentFilteredError("上游安全护栏")],
    }
    return VisionScript(replies)


async def document(factory: Factory, document_id: uuid.UUID) -> DocumentTable:
    row = await load_document(factory, document_id)
    assert row is not None
    return row


def stored_blocks(harness: IngestHarness, document_id: uuid.UUID) -> tuple[Block, ...]:
    doc, _ = load_blocks(harness.storage.objects[parsed_blocks_key(str(document_id))].data)
    return doc.blocks


def figure_digests(blocks: tuple[Block, ...]) -> list[str | None]:
    return [block.figure for block in blocks if block.kind is BlockKind.FIGURE]


def stored_figure_keys(harness: IngestHarness, document_id: uuid.UUID) -> list[str]:
    prefix = f"parsed/{document_id}/figures/"
    return sorted(key for key in harness.storage.objects if key.startswith(prefix))


def figure_warnings(row: DocumentTable) -> list[str]:
    return [code for code in row.parse_report["warnings"] if code.startswith("figures_")]


async def chunk_text(harness: IngestHarness, document_id: uuid.UUID) -> str:
    return "\n".join(chunk.content for chunk in await load_chunks(harness.factory, document_id))


# ---------------------------------------------------------------- md：解析 → 识别 → 分块 → 就绪


async def test_markdown_figures_are_described_into_ready_chunks(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    harness = figure_harness(test_settings, pg_session_factory, recorded(test_settings))
    kb_id = await create_figure_kb(harness)
    _, document_id = await seed_upload(harness, manual(), kb_id=kb_id, name="手册.md")

    await run_parse_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.FIGURE.value
    assert sent_names(harness) == [task_names.DESCRIBE_FIGURES]
    distinct = [digest(image) for image in (SHOT, FLOW, CHART, BLOCKED)]
    assert figure_digests(stored_blocks(harness, document_id)) == [
        distinct[0],
        distinct[1],
        distinct[2],
        distinct[3],
        distinct[1],
    ]
    keys = [parsed_figure_key(str(document_id), value) for value in distinct]
    assert stored_figure_keys(harness, document_id) == sorted(keys)
    for key in keys:  # 存的是处理过的图：不透明的转成 JPEG
        assert sniff_mime(harness.storage.objects[key].data) == JPEG_MIME
    assert figure_warnings(row) == []  # 「未识别」留给 figure 阶段按结果算
    markdown = harness.storage.objects[parsed_markdown_key(str(document_id))].data.decode()
    assert f"![](figure:{distinct[0][:12]})" in markdown

    await run_figure_stage(harness.ctx, document_id)
    assert len(harness.hub.chat_calls) == len(distinct)  # 同一张图两处，只调一次
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    stats = row.parse_report["figures"]
    assert (stats["found"], stats["content"]) == (FOUND, FOUND)
    assert (stats["described"], stats["failed"], stats["model"]) == (FOUND - 1, 1, VISION_MODEL)
    assert figure_warnings(row) == ["figures_failed:1", "figures_not_described:1"]
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]

    await run_chunk_stage(harness.ctx, document_id)
    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.error_code) == (DocumentStatus.READY.value, None)  # 一张失败不影响
    text = await chunk_text(harness, document_id)
    titles = ("[图] 下载目录的文件列表", "[图] 公文发文流程", "[图表] 2022–2025 年营收")
    positions = [text.index(title) for title in titles]
    assert positions == sorted(positions)  # 描述在图片原来的位置
    assert text.count("[图] 公文发文流程") == 2  # 正文、附录各一处
    assert "| 2024 | 约 19 |" in text
    assert "figure:" not in text
    markdown = harness.storage.objects[parsed_markdown_key(str(document_id))].data.decode()
    assert "[图] 下载目录的文件列表" in markdown  # content.md 按插回后的内容重写
    assert "figure:" not in markdown


async def test_only_figures_within_the_limit_are_stored(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    harness = figure_harness(test_settings, pg_session_factory, recorded(test_settings))
    kb_id = await create_figure_kb(harness, figure_max_per_document=2)
    _, document_id = await seed_upload(harness, manual(), kb_id=kb_id, name="手册.md")

    await run_parse_stage(harness.ctx, document_id)
    shot, flow = digest(SHOT), digest(FLOW)
    assert figure_digests(stored_blocks(harness, document_id)) == [shot, flow, flow]
    expected = [parsed_figure_key(str(document_id), value) for value in (shot, flow)]
    assert stored_figure_keys(harness, document_id) == sorted(expected)

    await run_figure_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.parse_report["figures"]["described"] == 3  # 截图一处、流程图两处
    assert figure_warnings(row) == ["figures_not_described:2"]  # 图表和被拦的那张没轮到


async def test_disabled_kb_keeps_f1_behaviour(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    harness = figure_harness(test_settings, pg_session_factory, recorded(test_settings))
    kb_id = await create_kb(harness)  # 默认 figure_mode=off
    _, document_id = await seed_upload(harness, manual(), kb_id=kb_id, name="手册.md")

    await run_parse_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]
    assert figure_digests(stored_blocks(harness, document_id)) == []
    assert stored_figure_keys(harness, document_id) == []
    assert figure_warnings(row) == [f"figures_not_described:{FOUND}"]
    assert harness.hub.chat_calls == []


# ---------------------------------------------------------------- PDF：本地页的图在 OCR 之后识别


async def test_pdf_local_page_figures_are_described_after_ocr(
    test_settings: Settings, pg_session_factory: Factory
) -> None:
    on_text_page = PdfPicture(drawn_image(color="crimson", fmt="JPEG"), 300, 200)
    on_scanned_page = PdfPicture(drawn_image(color="seagreen", fmt="JPEG"), 300, 200)
    data = pdf_bytes(
        ["Product manual page one explains the setup steps.", "alpha"],
        pictures={0: [on_text_page], 1: [on_scanned_page]},
    )
    script = VisionScript({sent(test_settings, on_text_page.data): [CHART_REPLY]})
    hub = ScriptedOcrHub(ocr_handler=echo_pdf_pages, chat_handler=script)
    harness = ocr_harness(test_settings, pg_session_factory, hub=hub)
    kb_id = await create_figure_kb(harness, ocr_model_or_route=OCR_ROUTE)
    _, document_id = await seed_upload(harness, data, kb_id=kb_id, name="manual.pdf")

    await run_parse_stage(harness.ctx, document_id)
    assert sent_names(harness) == [task_names.OCR_SUBMIT_DOCUMENT]
    kept = digest(on_text_page.data)
    # 第 2 页送 OCR：这页的图不存，块也会被 OCR 结果替换
    assert stored_figure_keys(harness, document_id) == [parsed_figure_key(str(document_id), kept)]

    await run_ocr_submit_stage(harness.ctx, document_id)
    assert sent_names(harness) == [task_names.OCR_POLL_DOCUMENT]
    await end_hold(harness, document_id)
    await run_ocr_poll_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.FIGURE.value
    assert sent_names(harness) == [task_names.DESCRIBE_FIGURES]
    figures = [b for b in stored_blocks(harness, document_id) if b.kind is BlockKind.FIGURE]
    assert [(block.figure, block.page) for block in figures] == [(kept, 1)]

    await run_figure_stage(harness.ctx, document_id)
    assert len(hub.chat_calls) == 1
    assert sent_names(harness) == [task_names.CHUNK_DOCUMENT]
    await run_chunk_stage(harness.ctx, document_id)
    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.status == DocumentStatus.READY.value
    text = await chunk_text(harness, document_id)
    assert "[图表] 2022–2025 年营收" in text
    assert "OCR body of alpha recognized." in text
