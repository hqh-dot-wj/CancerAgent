"""K1 解析：pptx 插件。"""

from __future__ import annotations

import pytest
from pptx import Presentation
from pptx.util import Inches

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import BlockKind, ParsedDocument, ParseError, ParseLimits
from app.knowledge.ingest.parsing.plugins.pptx import PptxPlugin
from tests.helpers.knowledge_parsing_samples import saved

pytestmark = pytest.mark.unit

H, P, TABLE = BlockKind.HEADING, BlockKind.PARAGRAPH, BlockKind.TABLE
TITLE_AND_CONTENT, BLANK = 1, 6  # 默认模板里的版式序号


def _sample() -> bytes:
    presentation = Presentation()
    first = presentation.slides.add_slide(presentation.slide_layouts[TITLE_AND_CONTENT])
    title = first.shapes.title
    assert title is not None
    title.text = "季度  总结"
    first.placeholders[1].text = "收入增长\n成本下降"
    group = first.shapes.add_group_shape()
    inner = group.shapes.add_group_shape()
    box = inner.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1))
    box.text_frame.text = "组内文字"
    table = first.shapes.add_table(3, 2, Inches(1), Inches(3), Inches(4), Inches(1)).table
    for (row, column), text in {(0, 0): "指标", (0, 1): "数值", (1, 0): "收入|万元"}.items():
        table.cell(row, column).text = text
    table.cell(1, 1).text = "100"
    second = presentation.slides.add_slide(presentation.slide_layouts[BLANK])
    note = second.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    note.text_frame.text = "第一行\v第二行"
    return saved(presentation)


def _parse(data: bytes, limits: ParseLimits | None = None) -> ParsedDocument:
    return PptxPlugin().parse(data, filename="a.pptx", limits=limits or ParseLimits())


def test_pptx_slides_become_pages() -> None:
    doc = _parse(_sample())
    assert [(block.kind, block.text, block.level, block.page) for block in doc.blocks] == [
        (H, "季度 总结", 1, 1),
        (P, "收入增长", 0, 1),
        (P, "成本下降", 0, 1),
        (P, "组内文字", 0, 1),
        (TABLE, "| 指标 | 数值 |\n| --- | --- |\n| 收入\\|万元 | 100 |", 0, 1),
        (P, "第一行\n第二行", 0, 2),
    ]
    assert doc.page_count == 2
    assert doc.ocr_pages == ()


def test_pptx_too_many_slides() -> None:
    with pytest.raises(ParseError) as error:
        _parse(_sample(), ParseLimits(max_pages=1))
    assert error.value.code is DocumentErrorCode.TOO_MANY_PAGES


def test_pptx_enforces_char_limit() -> None:
    with pytest.raises(ParseError) as error:
        _parse(_sample(), ParseLimits(max_chars=10))
    assert error.value.code is DocumentErrorCode.TEXT_TOO_LONG
