"""骨架：解析块结构、插件注册表、解析计划、纯文本插件、解析限制。"""

from __future__ import annotations

import pytest

from app.knowledge.enums import ParseMode
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import (
    Block,
    BlockKind,
    ParsedDocument,
    ParseDecision,
    ParseError,
    ParseLimits,
    TextBudget,
    decide,
    dump_blocks,
    extension_of,
    is_image,
    load_blocks,
    render_markdown,
    resolve_plugin,
    supported_extensions,
)
from app.knowledge.ingest.parsing.plugins.text import TextPlugin
from app.knowledge.ingest.parsing.registry import ParserRegistry

pytestmark = pytest.mark.unit

SAMPLE = ParsedDocument(
    blocks=(
        Block(BlockKind.HEADING, "安装", level=1, page=1),
        Block(BlockKind.PARAGRAPH, "先装依赖。", page=1),
        Block(BlockKind.LIST_ITEM, "第一步"),
        Block(BlockKind.LIST_ITEM, "第二步"),
        Block(BlockKind.CODE, "pip install x"),
        Block(BlockKind.TABLE, "| a |\n| --- |\n| 1 |", page=2),
    ),
    page_count=2,
    ocr_pages=(3,),
    warnings=("ocr_skipped_pages:3",),
)


def test_blocks_roundtrip_keeps_everything() -> None:
    raw = dump_blocks(SAMPLE, {"plugin": "pdf"})
    doc, report = load_blocks(raw)
    assert doc == SAMPLE
    assert report == {"plugin": "pdf"}
    assert b'"k":"heading","t":"\xe5\xae\x89\xe8\xa3\x85","l":1,"p":1' in raw
    assert b"page_titles" not in raw  # 不是幻灯片时不写，旧的 blocks.json 读出来也是 False


def test_blocks_roundtrip_keeps_slide_page_titles() -> None:
    slides = ParsedDocument(SAMPLE.blocks, SAMPLE.page_count, (2,), page_titles=True)
    doc, _ = load_blocks(dump_blocks(slides))
    assert doc == slides


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b'{"version": 3, "blocks": []}',
        b'{"version": 1}',
        b'{"version":1,"blocks":[{}]}',
    ],
)
def test_load_blocks_rejects_bad_payload(raw: bytes) -> None:
    with pytest.raises(ValueError, match=r"blocks\.json"):
        load_blocks(raw)


def test_render_markdown() -> None:
    assert render_markdown(SAMPLE.blocks) == (
        "# 安装\n\n先装依赖。\n\n- 第一步\n- 第二步\n\n```\npip install x\n```\n\n"
        "| a |\n| --- |\n| 1 |\n"
    )
    assert render_markdown([]) == ""


def test_registry_extension_and_magic_checks() -> None:
    assert ".txt" in supported_extensions()
    assert extension_of("报告.TXT ") == ".txt"
    assert is_image("scan.JPEG") and not is_image("a.pdf")
    assert resolve_plugin("a.txt", "你好".encode()).name == "text"
    with pytest.raises(ParseError) as unknown:
        resolve_plugin("a.exe", b"MZ")
    assert unknown.value.code is DocumentErrorCode.UNSUPPORTED_FILE_TYPE
    with pytest.raises(ParseError, match="不符"):
        resolve_plugin("a.txt", b"\x00\x01\x02")


def test_registry_rejects_duplicate_extensions() -> None:
    registry = ParserRegistry()
    registry.register(TextPlugin())
    with pytest.raises(ValueError, match="已由插件 text 注册"):
        registry.register(TextPlugin())


def test_parse_error_only_accepts_parse_codes() -> None:
    with pytest.raises(ValueError, match="白名单"):
        ParseError(DocumentErrorCode.EMBED_FAILED)


def test_limits_and_text_budget() -> None:
    limits = ParseLimits(max_pages=3, max_chars=5)
    limits.check_pages(3)
    with pytest.raises(ParseError) as pages:
        limits.check_pages(4)
    assert pages.value.code is DocumentErrorCode.TOO_MANY_PAGES
    budget = TextBudget(limits)
    assert budget.take("abc") == "abc"
    with pytest.raises(ParseError) as chars:
        budget.take("def")
    assert chars.value.code is DocumentErrorCode.TEXT_TOO_LONG


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "gbk", "big5"])
def test_text_plugin_decodes_and_splits_paragraphs(encoding: str) -> None:
    data = "第一段\r\n第二行\r\n\r\n  \r\n第二段".encode(encoding)
    plugin = resolve_plugin("a.txt", data)
    doc = plugin.parse(data, filename="a.txt", limits=ParseLimits())
    assert [block.text for block in doc.blocks] == ["第一段\n第二行", "第二段"]
    assert doc.page_count is None


def test_text_plugin_enforces_char_limit() -> None:
    with pytest.raises(ParseError) as error:
        TextPlugin().parse(b"x" * 10, filename="a.txt", limits=ParseLimits(max_chars=5))
    assert error.value.code is DocumentErrorCode.TEXT_TOO_LONG


def _pdf(pages: int, ocr_pages: tuple[int, ...]) -> ParsedDocument:
    text_pages = [page for page in range(1, pages + 1) if page not in ocr_pages]
    blocks = tuple(Block(BlockKind.PARAGRAPH, f"第{page}页", page=page) for page in text_pages)
    return ParsedDocument(blocks=blocks, page_count=pages, ocr_pages=ocr_pages)


def _decide(
    mode: ParseMode,
    parsed: ParsedDocument,
    *,
    ocr: bool = True,
    image: bool = False,
    pdf: bool = False,
) -> ParseDecision:
    return decide(mode=mode, parsed=parsed, ocr_available=ocr, is_image=image, is_pdf=pdf)


def test_decide_auto_sends_only_scanned_pages() -> None:
    decision = _decide(ParseMode.AUTO, _pdf(5, (2, 4)))
    assert decision.ocr_pages == (2, 4)
    assert not decision.whole_file
    assert decision.error_code is None
    assert decision.needs_ocr


def test_decide_auto_without_ocr_route_skips_pages_and_says_why() -> None:
    partial = _decide(ParseMode.AUTO, _pdf(5, (2, 4)), ocr=False)
    assert partial.ocr_pages == ()
    assert partial.error_code is None
    assert partial.warnings == ("ocr_skipped_pages:2,4", "ocr_rejected:OCR_ROUTE_MISSING")
    scanned = _decide(ParseMode.AUTO, _pdf(2, (1, 2)), ocr=False)
    assert scanned.error_code is DocumentErrorCode.OCR_UNAVAILABLE


def test_decide_local_never_calls_ocr() -> None:
    decision = _decide(ParseMode.LOCAL, _pdf(3, (1,)))
    assert not decision.needs_ocr
    assert decision.warnings == ("ocr_skipped_pages:1", "ocr_rejected:PARSE_MODE_LOCAL")
    scanned = _decide(ParseMode.LOCAL, _pdf(2, (1, 2)))
    assert scanned.error_code is DocumentErrorCode.OCR_REQUIRED
    clean = _decide(ParseMode.LOCAL, _pdf(3, ()))
    assert clean == _decide(ParseMode.AUTO, _pdf(3, ()))


def test_decide_ocr_mode_and_images() -> None:
    pdf = _pdf(3, ())
    whole = _decide(ParseMode.OCR, pdf, pdf=True)
    assert whole.whole_file and whole.needs_ocr
    missing = _decide(ParseMode.OCR, pdf, ocr=False, pdf=True)
    assert missing.error_code is DocumentErrorCode.OCR_UNAVAILABLE
    docx = ParsedDocument(blocks=(Block(BlockKind.PARAGRAPH, "正文"),), page_count=None)
    local = _decide(ParseMode.OCR, docx)
    assert not local.needs_ocr and local.error_code is None
    image = ParsedDocument(blocks=(), page_count=1, ocr_pages=(1,))
    for mode in ParseMode:
        decision = _decide(mode, image, ocr=False, image=True)
        assert decision.error_code is DocumentErrorCode.OCR_UNAVAILABLE
        assert _decide(mode, image, image=True).whole_file
