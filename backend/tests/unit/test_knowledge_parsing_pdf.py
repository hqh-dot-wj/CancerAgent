"""K1 解析：PDF 插件、子 PDF 与页数（K5 拆 OCR 作业用）。"""

from __future__ import annotations

import pytest

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import BlockKind, ParsedDocument, ParseError, ParseLimits
from app.knowledge.ingest.parsing.plugins import pdf as pdf_module
from app.knowledge.ingest.parsing.plugins.pdf import (
    MIN_TEXT_CHARS,
    PdfPlugin,
    build_sub_pdf,
    page_count,
)
from tests.helpers.knowledge_parsing_samples import pdf_bytes

pytestmark = pytest.mark.unit

PAGE_ONE = "First page has a real text layer.\nIt keeps going on a second line."
PAGE_FOUR = "Fourth page paragraph one is long enough.\n\nFourth page paragraph two."
SHORT = "Page 3"  # 不足 MIN_TEXT_CHARS 个非空白字符，按扫描页算


def _parse(data: bytes, limits: ParseLimits | None = None) -> ParsedDocument:
    return PdfPlugin().parse(data, filename="a.pdf", limits=limits or ParseLimits())


def _error(data: bytes, limits: ParseLimits | None = None) -> DocumentErrorCode:
    with pytest.raises(ParseError) as error:
        _parse(data, limits)
    return error.value.code


def test_pdf_mixed_pages_mark_scanned_ones_for_ocr() -> None:
    assert len(SHORT.replace(" ", "")) < MIN_TEXT_CHARS
    doc = _parse(pdf_bytes([PAGE_ONE, None, SHORT, PAGE_FOUR]))
    assert [(block.kind, block.text, block.page) for block in doc.blocks] == [
        (BlockKind.PARAGRAPH, PAGE_ONE, 1),
        (BlockKind.PARAGRAPH, "Fourth page paragraph one is long enough.", 4),
        (BlockKind.PARAGRAPH, "Fourth page paragraph two.", 4),
    ]
    assert doc.page_count == 4
    assert doc.ocr_pages == (2, 3)


def test_pdf_fully_scanned() -> None:
    doc = _parse(pdf_bytes([None, None]))
    assert doc.blocks == ()
    assert doc.ocr_pages == (1, 2)
    assert doc.page_count == 2


def test_pdf_errors() -> None:
    assert _error(pdf_bytes([PAGE_ONE], encrypted=True)) is DocumentErrorCode.ENCRYPTED_FILE
    assert _error(b"%PDF-1.7\nnot really a pdf") is DocumentErrorCode.PARSE_FAILED
    many = pdf_bytes([PAGE_ONE, PAGE_ONE, PAGE_ONE])
    assert _error(many, ParseLimits(max_pages=2)) is DocumentErrorCode.TOO_MANY_PAGES
    assert _error(many, ParseLimits(max_chars=80)) is DocumentErrorCode.TEXT_TOO_LONG


def test_pdf_library_error_becomes_parse_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(pdf: object, index: int) -> str:
        raise RuntimeError("内部细节 /secret/path")

    monkeypatch.setattr(pdf_module, "_page_text", broken)
    with pytest.raises(ParseError) as error:
        _parse(pdf_bytes([PAGE_ONE]))
    assert error.value.code is DocumentErrorCode.PARSE_FAILED
    assert "secret" not in error.value.detail
    # 锁要随异常释放，后面的调用不能被卡住
    assert page_count(pdf_bytes([PAGE_ONE])) == 1


def test_pdf_matches_magic_near_start() -> None:
    plugin = PdfPlugin()
    assert plugin.matches(pdf_bytes([PAGE_ONE])[:8192])
    assert plugin.matches(b"\r\n" * 10 + b"%PDF-1.4")
    assert not plugin.matches(b" " * 2048 + b"%PDF-1.4")
    assert not plugin.matches(b"PK\x03\x04")


def test_build_sub_pdf_keeps_given_order() -> None:
    data = pdf_bytes([PAGE_ONE, None, "Third page text that is long enough to keep.", PAGE_FOUR])
    sub = build_sub_pdf(data, [3, 1])
    assert page_count(sub) == 2
    doc = _parse(sub)
    assert [block.text for block in doc.blocks] == [
        "Third page text that is long enough to keep.",
        PAGE_ONE,
    ]
    assert [block.page for block in doc.blocks] == [1, 2]
    assert page_count(build_sub_pdf(data, [2])) == 1


@pytest.mark.parametrize("pages", [[], [0], [5], [1, 5]])
def test_build_sub_pdf_rejects_bad_page_numbers(pages: list[int]) -> None:
    with pytest.raises(ValueError, match="页"):
        build_sub_pdf(pdf_bytes([PAGE_ONE] * 4), pages)


def test_page_count_reports_unreadable_files() -> None:
    assert page_count(pdf_bytes([PAGE_ONE, None, None])) == 3
    with pytest.raises(ParseError) as encrypted:
        page_count(pdf_bytes([PAGE_ONE], encrypted=True))
    assert encrypted.value.code is DocumentErrorCode.ENCRYPTED_FILE
    with pytest.raises(ParseError) as broken:
        build_sub_pdf(b"%PDF-1.7\nbroken", [1])
    assert broken.value.code is DocumentErrorCode.PARSE_FAILED
