"""入库流水线（真实 PostgreSQL + 替身）：解析 → 分块 → 向量化 → 就绪，
以及解析、分块阶段的各种失败。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import update

from app.core.config import Settings
from app.core.storage import parsed_blocks_key, parsed_local_key, parsed_markdown_key
from app.core.utils import sha256_hex
from app.knowledge import task_names
from app.knowledge.enums import DocumentStage, DocumentStatus, ParseMode
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest import parse_stage
from app.knowledge.ingest.chunk_stage import run_chunk_stage
from app.knowledge.ingest.embedding import run_embed_stage
from app.knowledge.ingest.parse_stage import run_parse_stage
from app.knowledge.ingest.parsing import (
    Block,
    BlockKind,
    ParsedDocument,
    ParseLimits,
    load_blocks,
)
from app.knowledge.tables import DocumentTable, TermTable
from app.knowledge.text import ANALYZER_VERSION, embed_text, paragraph_sha
from app.model_hub.domain import DataResidency, EmbedInputKind
from tests.helpers.knowledge_ingest_support import (
    OCR_ROUTE,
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
    run_pipeline,
    seed_upload,
)
from tests.helpers.knowledge_seed import SEED_OWNER_ID

pytestmark = pytest.mark.integration

SMALL_POLICY = {
    "paragraph_max_chars": 200,
    "chunk_min_chars": 20,
    "chunk_max_chars": 100,
    "overlap_sentences": 1,
}
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 17


def sample_text() -> bytes:
    paragraphs = [
        "".join(f"{topic}第{i:02d}句说明。" for i in range(14))
        for topic in ("产品介绍", "安装步骤", "注意事项")
    ]
    return "\n\n".join(paragraphs).encode("utf-8")


@pytest.fixture
def harness(test_settings: Settings, pg_session_factory: Factory) -> IngestHarness:
    return make_harness(test_settings, pg_session_factory)


async def document(factory: Factory, document_id: uuid.UUID) -> DocumentTable:
    row = await load_document(factory, document_id)
    assert row is not None
    return row


async def assert_failed(
    harness: IngestHarness, document_id: uuid.UUID, code: DocumentErrorCode, stage: DocumentStage
) -> DocumentTable:
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage, row.error_code) == (
        DocumentStatus.FAILED.value,
        stage.value,
        code.value,
    )
    assert row.lease_token is None
    return row


async def test_text_document_becomes_ready(harness: IngestHarness) -> None:
    kb_id = await create_kb(harness, pending_space_id=2, chunk_policy=SMALL_POLICY)
    _, document_id = await seed_upload(harness, sample_text(), kb_id=kb_id)

    await run_parse_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert row.parse_report["plugin"] == "text"
    assert row.parse_report["warnings"] == []
    assert parsed_blocks_key(str(document_id)) in harness.storage.objects
    markdown = harness.storage.objects[parsed_markdown_key(str(document_id))]
    assert markdown.data.decode("utf-8").startswith("产品介绍第00句说明。")
    assert [(task.name, task.args) for task in harness.queue.take()] == [
        (task_names.CHUNK_DOCUMENT, (str(document_id),))
    ]

    await run_chunk_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.stage, row.build_version, row.active_version) == (DocumentStage.EMBED.value, 1, 0)
    assert harness.queue.names() == [task_names.EMBED_DOCUMENT]
    harness.queue.take()
    paragraphs = await load_paragraphs(harness.factory, document_id)
    chunks = await load_chunks(harness.factory, document_id)
    assert [p.position for p in paragraphs] == [0, 1, 2]
    assert all(p.content_sha == paragraph_sha(p.content) for p in paragraphs)
    assert len(chunks) > len(paragraphs)
    assert [c.position for c in chunks] == list(range(len(chunks)))
    titles = {p.id: p.title_path for p in paragraphs}
    for chunk in chunks:
        assert len(chunk.content) <= SMALL_POLICY["chunk_max_chars"]
        assert chunk.content_sha == sha256_hex(
            embed_text(titles[chunk.paragraph_id], chunk.content)
        )
        assert (chunk.doc_version, chunk.enabled) == (1, False)
        assert (chunk.analyzer_version, chunk.term_version) == (ANALYZER_VERSION, 0)
        assert chunk.tsv

    await run_embed_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage, row.active_version, row.build_version) == (
        DocumentStatus.READY.value,
        None,
        1,
        None,
    )
    assert all(chunk.enabled for chunk in await load_chunks(harness.factory, document_id))
    assert await count_vectors(harness.factory, document_id) == {1: len(chunks), 2: len(chunks)}
    assert await enabled_vectors(harness.factory, document_id) == {True}
    kb = await load_kb(harness.factory, kb_id)
    assert kb is not None
    assert (kb.chunk_count, kb.document_count) == (len(chunks), 1)
    assert harness.queue.sent == []
    assert {call.space_id for call in harness.hub.embed_calls} == {1, 2}
    for call in harness.hub.embed_calls:
        assert call.input_kind is EmbedInputKind.DOCUMENT
        assert call.attribution.user_id == SEED_OWNER_ID
        assert call.attribution.max_data_residency is DataResidency.OVERSEAS
    assert_stage_timings(row, ("parse", "chunk", "embed"))


def assert_stage_timings(row: DocumentTable, stages: tuple[str, ...]) -> None:
    """一次完整入库后各阶段都有开始、结束、耗时，且只跑了一次；就绪晚于构建开始。"""
    assert set(row.stage_timings) == set(stages)
    for stage in stages:
        entry = row.stage_timings[stage]
        assert entry["runs"] == 1, stage
        assert entry["started_at"] <= entry["finished_at"], stage
        assert entry["ms"] >= 0, stage
    assert row.build_started_at is not None and row.ready_at is not None
    assert row.ready_at > row.build_started_at


async def test_markdown_headings_become_title_path(harness: IngestHarness) -> None:
    # 正文不短于分块下限（默认 100 字），不触发短段合并
    install, configure = "先装依赖。" * 20, "填写密钥。" * 20
    data = f"# 安装\n\n{install}\n\n## 配置\n\n{configure}\n".encode()
    _, document_id = await seed_upload(harness, data, name="指南.md")
    await run_pipeline(harness, document_id)
    assert (await document(harness.factory, document_id)).status == DocumentStatus.READY.value
    paragraphs = await load_paragraphs(harness.factory, document_id)
    assert [(p.title_path, p.content) for p in paragraphs] == [
        (["安装"], install),
        (["安装", "配置"], configure),
    ]
    chunks = await load_chunks(harness.factory, document_id)
    assert chunks[1].content_sha == sha256_hex(embed_text(["安装", "配置"], configure))


async def test_figures_are_counted_without_changing_text(harness: IngestHarness) -> None:
    # 公众号另存的 md：懒加载占位图 + 外链图；图片只计数告警，正文和没有图时一样
    body = "正文内容。" * 30
    placeholder = "data:image/svg+xml,%3Csvg width='1px' height='1px'%3E%3C/svg%3E"
    data = f"# 文章\n\n{body}\n\n![图片]({placeholder})\n\n![](https://x.example/a.png)\n".encode()
    _, document_id = await seed_upload(harness, data, name="文章.md")
    await run_pipeline(harness, document_id)
    row = await document(harness.factory, document_id)
    assert row.status == DocumentStatus.READY.value
    assert row.parse_report["figures"] == {
        "found": 2,
        "content": 0,
        "filtered": {},
        "unreadable": {"placeholder": 1, "linked": 1},
    }
    assert row.parse_report["warnings"] == ["figures_unreadable:2"]
    paragraphs = await load_paragraphs(harness.factory, document_id)
    assert [(p.title_path, p.content) for p in paragraphs] == [(["文章"], body)]
    assert row.parse_report["cleaning"] == {
        "chars_in": 2 + len(body),
        "chars_removed": 0,
        "page_edges": 0,
        "watermarks": 0,
        "boilerplate": 0,
    }


BOILERPLATE = ("点击上方蓝字关注我们", "预览时标签不可点", "继续滑动看下一个", "轻触阅读原文")


async def test_chunk_stage_writes_cleaning_stats_and_replaces_noise_warning(
    harness: IngestHarness,
) -> None:
    """分块阶段把清洗统计并进 parse_report.cleaning；去掉的字超过 30% 时告警 noise_high，
    重新分块时按告警码替换，不会留下旧的、也不会重复。"""
    body = "正文内容。" * 10
    noise = "\n\n".join(BOILERPLATE * 2)
    data = f"# 文章\n\n{body}\n\n{noise}\n".encode()
    _, document_id = await seed_upload(harness, data, name="文章.md")
    await run_pipeline(harness, document_id)
    row = await document(harness.factory, document_id)
    assert row.status == DocumentStatus.READY.value
    removed = 2 * sum(len(line) for line in BOILERPLATE)
    chars_in = 2 + len(body) + removed
    assert row.parse_report["cleaning"] == {
        "chars_in": chars_in,
        "chars_removed": removed,
        "page_edges": 0,
        "watermarks": 0,
        "boilerplate": 2 * len(BOILERPLATE),
    }
    warning = f"noise_high:{round(removed / chars_in * 100)}"
    assert row.parse_report["warnings"] == [warning]
    assert row.parse_report["plugin"] == "markdown"  # 按键合并，解析阶段写的内容还在

    # 只重新分块：上次的 noise_high（连同一条过时的）按码换成这次的，别的告警不动
    stale = [*row.parse_report["warnings"], "figures_unreadable:1", "noise_high:99"]
    async with harness.factory() as session:
        await session.execute(
            update(DocumentTable)
            .where(DocumentTable.id == document_id)
            .values(
                status=DocumentStatus.PROCESSING.value,
                stage=DocumentStage.CHUNK.value,
                parse_report=row.parse_report | {"warnings": stale},
            )
        )
        await session.commit()
    await run_chunk_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.stage, row.build_version) == (DocumentStage.EMBED.value, 2)
    assert row.parse_report["warnings"] == ["figures_unreadable:1", warning]
    assert row.parse_report["cleaning"]["boilerplate"] == 2 * len(BOILERPLATE)


@pytest.mark.parametrize("stored", [b"HELLO WORLD", b"short"])
async def test_checksum_mismatch(harness: IngestHarness, stored: bytes) -> None:
    _, document_id = await seed_upload(harness, b"hello world", upload=False)
    row = await document(harness.factory, document_id)
    harness.storage.upload(row.storage_key, stored)
    await run_parse_stage(harness.ctx, document_id)
    await assert_failed(
        harness, document_id, DocumentErrorCode.CHECKSUM_MISMATCH, DocumentStage.PARSE
    )
    assert harness.queue.sent == []


async def test_missing_raw_object(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"hello", upload=False)
    await run_parse_stage(harness.ctx, document_id)
    row = await assert_failed(
        harness, document_id, DocumentErrorCode.STORAGE_ERROR, DocumentStage.PARSE
    )
    assert row.error_detail == "原文件不存在"


@pytest.mark.parametrize(("name", "data"), [("手册.txt", b"\x00\x01binary"), ("手册.xyz", b"text")])
async def test_unsupported_file(harness: IngestHarness, name: str, data: bytes) -> None:
    _, document_id = await seed_upload(harness, data, name=name)
    await run_parse_stage(harness.ctx, document_id)
    await assert_failed(
        harness, document_id, DocumentErrorCode.UNSUPPORTED_FILE_TYPE, DocumentStage.PARSE
    )


async def test_image_goes_to_ocr_stage(harness: IngestHarness) -> None:
    kb_id = await create_kb(harness, ocr_model_or_route=OCR_ROUTE)
    _, document_id = await seed_upload(
        harness, PNG, kb_id=kb_id, name="扫描.png", ocr_jobs={"jobs": ["old"]}
    )
    await run_parse_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.status, row.stage, row.page_count, row.ocr_jobs) == (
        DocumentStatus.PROCESSING.value,
        DocumentStage.OCR.value,
        1,
        None,
    )
    report = row.parse_report
    assert (report["ocr_whole_file"], report["pages_total"], report["pages_local"]) == (True, 1, 0)
    assert report["pages_ocr"] == 1
    local, stored_report = load_blocks(
        harness.storage.objects[parsed_local_key(str(document_id))].data
    )
    assert local.ocr_pages == (1,)
    assert stored_report == report
    assert parsed_blocks_key(str(document_id)) not in harness.storage.objects
    assert [(task.name, task.args) for task in harness.queue.sent] == [
        (task_names.OCR_SUBMIT_DOCUMENT, (str(document_id),))
    ]


async def test_image_without_ocr_route_fails(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, PNG, name="扫描.png")
    await run_parse_stage(harness.ctx, document_id)
    await assert_failed(
        harness, document_id, DocumentErrorCode.OCR_UNAVAILABLE, DocumentStage.PARSE
    )


class ScannedPdf:
    """第 2 页没有文字层的三页 PDF（替身）。"""

    name = "fake-pdf"
    extensions = frozenset({".pdf"})

    def __init__(
        self,
        *,
        pages: int = 3,
        ocr_pages: tuple[int, ...] = (2,),
        text: bool = True,
        page_titles: bool = False,
    ) -> None:
        self.pages = pages
        self.ocr_pages = ocr_pages
        self.text = text
        self.page_titles = page_titles

    def matches(self, head: bytes) -> bool:
        return True

    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument:
        blocks = (
            (
                Block(BlockKind.PARAGRAPH, "第一页文字。", page=1),
                Block(BlockKind.PARAGRAPH, "第三页文字。", page=3),
            )
            if self.text
            else ()
        )
        return ParsedDocument(
            blocks=blocks,
            page_count=self.pages,
            ocr_pages=self.ocr_pages,
            page_titles=self.page_titles,
        )


def use_plugin(monkeypatch: pytest.MonkeyPatch, plugin: ScannedPdf) -> None:
    monkeypatch.setattr(parse_stage, "resolve_plugin", lambda _name, _data: plugin)


async def test_pages_without_text_go_to_ocr(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_plugin(monkeypatch, ScannedPdf())
    kb_id = await create_kb(harness, ocr_model_or_route=OCR_ROUTE)
    _, document_id = await seed_upload(harness, b"%PDF-1.7", kb_id=kb_id, name="扫描件.pdf")
    await run_parse_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.OCR.value
    report = row.parse_report
    assert (report["pages_total"], report["pages_local"], report["pages_ocr"]) == (3, 2, 1)
    assert report["ocr_whole_file"] is False
    local, _ = load_blocks(harness.storage.objects[parsed_local_key(str(document_id))].data)
    assert local.ocr_pages == (2,)
    assert [block.text for block in local.blocks] == ["第一页文字。", "第三页文字。"]


async def test_slide_page_titles_go_into_local_json(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """幻灯片式 PDF 的 page_titles 随 local.json 存下：合并 OCR 结果时按页提标题要用。"""
    use_plugin(monkeypatch, ScannedPdf(page_titles=True))
    kb_id = await create_kb(harness, ocr_model_or_route=OCR_ROUTE)
    _, document_id = await seed_upload(harness, b"%PDF-1.7", kb_id=kb_id, name="幻灯片.pdf")
    await run_parse_stage(harness.ctx, document_id)
    local, _ = load_blocks(harness.storage.objects[parsed_local_key(str(document_id))].data)
    assert (local.ocr_pages, local.page_titles) == ((2,), True)


async def test_local_mode_skips_ocr_pages(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_plugin(monkeypatch, ScannedPdf())
    kb_id = await create_kb(harness, parse_mode=ParseMode.LOCAL.value, ocr_model_or_route=OCR_ROUTE)
    _, document_id = await seed_upload(harness, b"%PDF-1.7", kb_id=kb_id, name="扫描件.pdf")
    await run_parse_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert row.parse_report["warnings"] == ["ocr_skipped_pages:2", "ocr_rejected:PARSE_MODE_LOCAL"]
    assert harness.queue.names() == [task_names.CHUNK_DOCUMENT]


async def test_auto_mode_without_ocr_route_skips_pages_and_says_why(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_plugin(monkeypatch, ScannedPdf())
    kb_id = await create_kb(harness)
    _, document_id = await seed_upload(harness, b"%PDF-1.7", kb_id=kb_id, name="扫描件.pdf")
    await run_parse_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert row.stage == DocumentStage.CHUNK.value
    assert row.parse_report["warnings"] == ["ocr_skipped_pages:2", "ocr_rejected:OCR_ROUTE_MISSING"]
    assert harness.queue.names() == [task_names.CHUNK_DOCUMENT]


async def test_local_mode_without_any_text_fails(
    harness: IngestHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_plugin(monkeypatch, ScannedPdf(pages=2, ocr_pages=(1, 2), text=False))
    kb_id = await create_kb(harness, parse_mode=ParseMode.LOCAL.value)
    _, document_id = await seed_upload(harness, b"%PDF-1.7", kb_id=kb_id, name="扫描件.pdf")
    await run_parse_stage(harness.ctx, document_id)
    await assert_failed(harness, document_id, DocumentErrorCode.OCR_REQUIRED, DocumentStage.PARSE)


async def test_blank_document_fails_as_empty(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, b"  \n\n \t \n")
    await run_parse_stage(harness.ctx, document_id)
    await run_chunk_stage(harness.ctx, document_id)
    await assert_failed(harness, document_id, DocumentErrorCode.EMPTY_DOCUMENT, DocumentStage.CHUNK)
    assert await load_chunks(harness.factory, document_id) == []


async def test_corrupt_or_missing_blocks_fail_chunk(harness: IngestHarness) -> None:
    kb_id, corrupt_id = await seed_upload(harness, b"a", stage=DocumentStage.CHUNK)
    harness.storage.upload(parsed_blocks_key(str(corrupt_id)), b"not json")
    _, missing_id = await seed_upload(
        harness, b"b", kb_id=kb_id, name="b.txt", stage=DocumentStage.CHUNK
    )
    await run_chunk_stage(harness.ctx, corrupt_id)
    await run_chunk_stage(harness.ctx, missing_id)
    await assert_failed(harness, corrupt_id, DocumentErrorCode.PARSE_FAILED, DocumentStage.CHUNK)
    await assert_failed(harness, missing_id, DocumentErrorCode.STORAGE_ERROR, DocumentStage.CHUNK)


async def test_duplicate_delivery_is_noop(harness: IngestHarness) -> None:
    _, document_id = await seed_upload(harness, sample_text())
    await run_parse_stage(harness.ctx, document_id)
    await run_parse_stage(harness.ctx, document_id)
    assert harness.queue.names() == [task_names.CHUNK_DOCUMENT]
    await run_chunk_stage(harness.ctx, document_id)
    await run_chunk_stage(harness.ctx, document_id)
    assert harness.queue.names() == [task_names.CHUNK_DOCUMENT, task_names.EMBED_DOCUMENT]


async def test_broker_failure_still_commits_stage(harness: IngestHarness) -> None:
    harness.queue.fail = True
    _, document_id = await seed_upload(harness, sample_text())
    await run_parse_stage(harness.ctx, document_id)
    row = await document(harness.factory, document_id)
    assert (row.stage, row.lease_token) == (DocumentStage.CHUNK.value, None)


async def test_chunks_use_knowledge_base_terms(harness: IngestHarness) -> None:
    kb_id = await create_kb(harness, term_version=1)
    async with harness.factory() as session:
        session.add(TermTable(kb_id=kb_id, term="灵犀平台", created_by=SEED_OWNER_ID))
        await session.commit()
    _, document_id = await seed_upload(harness, "欢迎使用灵犀平台。".encode(), kb_id=kb_id)
    await run_parse_stage(harness.ctx, document_id)
    await run_chunk_stage(harness.ctx, document_id)
    (chunk,) = await load_chunks(harness.factory, document_id)
    assert "'灵犀平台'" in chunk.tsv
    assert chunk.term_version == 1
