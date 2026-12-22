"""K1 解析：PDF 插件、子 PDF 与页数（K5 拆 OCR 作业用）。"""

from __future__ import annotations

import hashlib
from typing import Any

import pypdfium2 as pdfium
import pytest

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import BlockKind, ParsedDocument, ParseError, ParseLimits
from app.knowledge.ingest.parsing.ir import FigureNote, FigureSkip
from app.knowledge.ingest.parsing.plugins import pdf as pdf_module
from app.knowledge.ingest.parsing.plugins.pdf import (
    MIN_TEXT_CHARS,
    PdfPlugin,
    build_sub_pdf,
    page_count,
)
from tests.helpers.knowledge_parsing_samples import PdfPicture, figure_image, pdf_bytes

pytestmark = pytest.mark.unit

PAGE_ONE = "First page has a real text layer.\nIt keeps going on a second line."
PAGE_FOUR = "Fourth page paragraph one is long enough.\n\nFourth page paragraph two."
SHORT = "Page 3"  # 不足 MIN_TEXT_CHARS 个非空白字符，按扫描页算
CHART = PdfPicture(figure_image(fmt="JPEG"), 300, 200)
PHOTO = PdfPicture(figure_image(320, 240, color="seagreen", fmt="JPEG"), 320, 240)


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


def test_pdf_text_limit_stops_reading_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """边读边扣字数：超过上限就停，后面的页不再取文字（不把几千页的文字都攒下来再判断）。"""
    read: list[object] = []
    original = pdf_module._page_text

    def counted(page: object) -> str:
        read.append(page)
        return original(page)

    monkeypatch.setattr(pdf_module, "_page_text", counted)
    many = pdf_bytes([PAGE_ONE, PAGE_ONE, PAGE_ONE, PAGE_ONE])
    limits = ParseLimits(max_chars=len(PAGE_ONE) * 3 // 2)  # 一页半：读到第 2 页超限
    assert _error(many, limits) is DocumentErrorCode.TEXT_TOO_LONG
    assert len(read) == 2


def test_pdf_library_error_becomes_parse_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(page: object) -> str:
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


def _digest(picture: PdfPicture) -> str:
    return hashlib.sha256(picture.data).hexdigest()


def _raw(width: int, height: int) -> PdfPicture:
    """未压缩的黑图；尺寸就能下结论的不会被取出来。"""
    return PdfPicture(bytes(width * height * 3), width, height, jpeg=False)


def test_pdf_registers_figures_after_page_text() -> None:
    pages = [PAGE_ONE, None, PAGE_FOUR]
    pictures = {
        0: [CHART, _raw(20, 20), _raw(1200, 50)],
        1: [CHART],  # 扫描页整页交给 OCR，不在本地取图
        2: [PdfPicture(PHOTO.data, PHOTO.width, PHOTO.height, in_form=True)],
    }
    plain = _parse(pdf_bytes(pages))
    doc = _parse(pdf_bytes(pages, pictures=pictures))
    assert doc.blocks == plain.blocks
    assert doc.ocr_pages == plain.ocr_pages == (2,)
    assert plain.figures == ()
    assert doc.figures == (
        FigureNote(1, 1, _digest(CHART), None),  # JPEG 原样取出，摘要就是原文件的
        FigureNote(1, 1, None, FigureSkip.SMALL),
        FigureNote(1, 1, None, FigureSkip.THIN),
        FigureNote(3, 3, _digest(PHOTO), None),  # Form XObject 里的
    )


def test_pdf_unreadable_figure_is_logged_not_fatal(caplog: pytest.LogCaptureFixture) -> None:
    short = PdfPicture(b"\x01" * 10, 300, 200, jpeg=False)  # 像素数据不够 300×200
    doc = _parse(pdf_bytes([PAGE_ONE], pictures={0: [short, CHART, _raw(300, 200)]}))
    assert [block.text for block in doc.blocks] == [PAGE_ONE]
    assert [note.skip for note in doc.figures] == [FigureSkip.BROKEN, None, FigureSkip.BLANK]
    assert "第 1 页有图片取不出来" in caplog.text


def _count_extractions(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    extracted: list[object] = []
    extract = pdfium.PdfImage.extract

    def counting(self: Any, dest: Any, *args: Any, **kwargs: Any) -> None:
        extracted.append(self)
        extract(self, dest, *args, **kwargs)

    monkeypatch.setattr(pdfium.PdfImage, "extract", counting)
    return extracted


def test_pdf_stops_extracting_after_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    extracted = _count_extractions(monkeypatch)
    data = pdf_bytes([PAGE_ONE, PAGE_ONE], pictures={0: [CHART], 1: [PHOTO, _raw(9, 9)]})
    doc = _parse(data, ParseLimits(figure_max_inspected=1))
    assert doc.figures is not None
    assert [note.skip for note in doc.figures] == [
        None,
        FigureSkip.OVER_LIMIT,
        FigureSkip.SMALL,  # 尺寸能下结论的照常记原因
    ]
    assert len(extracted) == 1


def test_pdf_pixel_limit_comes_from_parse_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    extracted = _count_extractions(monkeypatch)
    data = pdf_bytes([PAGE_ONE], pictures={0: [CHART, PHOTO]})
    doc = _parse(data, ParseLimits(figure_max_pixels=CHART.width * CHART.height))
    assert doc.figures is not None
    assert [note.skip for note in doc.figures] == [None, FigureSkip.TOO_LARGE]  # PHOTO 是 320×240
    assert len(extracted) == 1  # 超限的不取字节


def test_pdf_keeps_extracted_figure_images_only_when_asked() -> None:
    form_photo = PdfPicture(PHOTO.data, PHOTO.width, PHOTO.height, in_form=True)
    pictures = {0: [CHART, _raw(20, 20)], 1: [form_photo, CHART]}
    data = pdf_bytes([PAGE_ONE, PAGE_FOUR], pictures=pictures)
    plain = _parse(data)
    kept = _parse(data, ParseLimits(figure_keep=5))
    assert plain.figure_images == {}
    assert kept.blocks == plain.blocks
    assert kept.figures == plain.figures
    # JPEG 原样取出：留下的就是原文件的字节；CHART 出现在两页上，只留一份
    assert kept.figure_images == {_digest(CHART): CHART.data, _digest(PHOTO): PHOTO.data}
    assert list(kept.figure_images) == [_digest(CHART), _digest(PHOTO)]
    assert _parse(data, ParseLimits(figure_keep=1)).figure_images == {_digest(CHART): CHART.data}


def test_page_count_reports_unreadable_files() -> None:
    assert page_count(pdf_bytes([PAGE_ONE, None, None])) == 3
    with pytest.raises(ParseError) as encrypted:
        page_count(pdf_bytes([PAGE_ONE], encrypted=True))
    assert encrypted.value.code is DocumentErrorCode.ENCRYPTED_FILE
    with pytest.raises(ParseError) as broken:
        build_sub_pdf(b"%PDF-1.7\nbroken", [1])
    assert broken.value.code is DocumentErrorCode.PARSE_FAILED
