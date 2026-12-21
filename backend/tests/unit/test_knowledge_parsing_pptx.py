"""K1 解析：pptx 插件。"""

from __future__ import annotations

import hashlib
import io
from typing import Any

import pytest
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Inches

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import BlockKind, ParsedDocument, ParseError, ParseLimits
from app.knowledge.ingest.parsing.ir import FigureNote, FigureSkip
from app.knowledge.ingest.parsing.plugins.pptx import PptxPlugin
from tests.helpers.knowledge_parsing_samples import figure_image, saved

pytestmark = pytest.mark.unit

H, P, TABLE = BlockKind.HEADING, BlockKind.PARAGRAPH, BlockKind.TABLE
TITLE_AND_CONTENT, BLANK, PICTURE_WITH_CAPTION = 1, 6, 8  # 默认模板里的版式序号
CHART = figure_image()
PHOTO = figure_image(320, 240, color="seagreen")
LOGO = figure_image(200, 200, color="crimson")
ICON = figure_image(24, 24)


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


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _picture(shapes: Any, data: bytes) -> Any:
    return shapes.add_picture(io.BytesIO(data), Inches(1), Inches(1))


def _blip(picture: Any) -> Any:
    return picture.element.xpath(".//a:blip")[0]


def _figure_sample() -> bytes:
    presentation = Presentation()
    first = presentation.slides.add_slide(presentation.slide_layouts[TITLE_AND_CONTENT])
    first.shapes.title.text = "第一页"
    first.placeholders[1].text = "正文"
    _picture(first.shapes, CHART)
    _picture(first.shapes.add_group_shape().shapes, PHOTO)
    first.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1)).text_frame.text = "图后"
    linked = _blip(_picture(first.shapes, PHOTO))
    del linked.attrib[qn("r:embed")]
    linked.set(qn("r:link"), first.part.relate_to("https://example.com/a.png", RT.IMAGE, True))
    chart_data = CategoryChartData()
    chart_data.categories = ["一季度", "二季度"]
    chart_data.add_series("收入", (1, 2))
    size = (Inches(1), Inches(1), Inches(4), Inches(3))
    first.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, *size, chart_data)
    _picture(first.shapes, LOGO)
    second = presentation.slides.add_slide(presentation.slide_layouts[PICTURE_WITH_CAPTION])
    second.shapes.title.text = "第二页"
    second.placeholders[1].insert_picture(io.BytesIO(PHOTO))
    second.placeholders[2].text = "说明"
    _picture(second.shapes, LOGO)
    third = presentation.slides.add_slide(presentation.slide_layouts[BLANK])
    _picture(third.shapes, LOGO)
    _picture(third.shapes, ICON)
    _blip(_picture(third.shapes, CHART)).set(qn("r:embed"), "rId999")
    return saved(presentation)


def test_pptx_registers_pictures_in_shape_order() -> None:
    doc = _parse(_figure_sample())
    assert [(block.kind, block.text, block.page) for block in doc.blocks] == [
        (H, "第一页", 1),
        (P, "正文", 1),
        (P, "图后", 1),
        (H, "第二页", 2),
        (P, "说明", 2),
    ]
    assert doc.figures == (
        FigureNote(2, 1, _digest(CHART), None),
        FigureNote(2, 1, _digest(PHOTO), None),  # 组合形状里的
        FigureNote(3, 1, None, FigureSkip.LINKED),
        FigureNote(3, 1, _digest(LOGO), FigureSkip.REPEATED),  # 原生图表在它前面，不登记
        FigureNote(4, 2, _digest(PHOTO), None),  # 占位符里的图片
        FigureNote(5, 2, _digest(LOGO), FigureSkip.REPEATED),
        FigureNote(5, 3, _digest(LOGO), FigureSkip.REPEATED),  # 出现在 3 页上
        FigureNote(5, 3, _digest(ICON), FigureSkip.SMALL),
        FigureNote(5, 3, None, FigureSkip.BROKEN),
    )


def test_pptx_without_pictures_reports_none_found() -> None:
    doc = _parse(_sample(), ParseLimits(figure_keep=5))
    assert doc.figures == ()
    assert doc.figure_images == {}


def test_pptx_keeps_content_pictures_but_not_repeated_ones() -> None:
    data = _figure_sample()
    plain = _parse(data)
    kept = _parse(data, ParseLimits(figure_keep=3))
    assert plain.figure_images == {}
    assert kept.blocks == plain.blocks
    assert kept.figures == plain.figures
    # LOGO 出现在 3 页上，记成重复图，不留也不占名额；ICON 是小图标
    assert kept.figure_images == {_digest(CHART): CHART, _digest(PHOTO): PHOTO}
    assert list(kept.figure_images) == [_digest(CHART), _digest(PHOTO)]
