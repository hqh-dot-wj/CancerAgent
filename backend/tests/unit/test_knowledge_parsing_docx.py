"""K1 解析：docx 插件。"""

from __future__ import annotations

import hashlib
import io
from typing import Any

import docx
import pytest
from docx.enum.style import WD_STYLE_TYPE
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import BlockKind, ParsedDocument, ParseError, ParseLimits
from app.knowledge.ingest.parsing.ir import FigureNote, FigureSkip
from app.knowledge.ingest.parsing.plugins.docx import DocxPlugin
from tests.helpers.knowledge_parsing_samples import figure_image, saved, with_entry

pytestmark = pytest.mark.unit

H, P, LI, TABLE = BlockKind.HEADING, BlockKind.PARAGRAPH, BlockKind.LIST_ITEM, BlockKind.TABLE
CHART = figure_image()
PHOTO = figure_image(320, 240, color="seagreen")
ICON = figure_image(24, 24)
_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:v="urn:schemas-microsoft-com:vml" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"'
)


def _set_property(paragraph: Paragraph, tag: str, children: dict[str, str]) -> None:
    """直接写段落属性：python-docx 没有设置大纲级别、编号的公开接口。"""
    element = OxmlElement(tag)
    if tag == "w:outlineLvl":
        element.set(qn("w:val"), children["val"])
    else:
        for child_tag, value in children.items():
            child = OxmlElement(child_tag)
            child.set(qn("w:val"), value)
            element.append(child)
    paragraph._p.get_or_add_pPr().append(element)


def _sample() -> bytes:
    document = docx.Document()
    document.add_heading("总则", level=1)
    document.add_paragraph("第一段正文。\n段内换行")
    document.add_paragraph("   ")
    chinese = document.styles.add_style("标题 2", WD_STYLE_TYPE.PARAGRAPH)
    document.add_paragraph("中文样式名的标题", style=chinese)
    derived = document.styles.add_style("我的标题", WD_STYLE_TYPE.PARAGRAPH)
    derived.base_style = document.styles["Heading 3"]
    document.add_paragraph("继承大纲级别的标题", style=derived)
    _set_property(document.add_paragraph("段落自带大纲级别"), "w:outlineLvl", {"val": "1"})
    _set_property(document.add_paragraph("大纲级别是正文"), "w:outlineLvl", {"val": "9"})
    document.add_paragraph("列表样式", style="List Bullet")
    numbered = document.add_paragraph("带编号的段落")
    _set_property(numbered, "w:numPr", {"w:ilvl": "0", "w:numId": "1"})
    removed = document.add_paragraph("去掉编号的段落")
    _set_property(removed, "w:numPr", {"w:ilvl": "0", "w:numId": "0"})
    table = document.add_table(rows=4, cols=3)
    for cell, text in zip(table.rows[0].cells, ["名称", "说明", "备注"], strict=True):
        cell.text = text
    table.cell(1, 0).text = "a|b"
    merged = table.cell(1, 1).merge(table.cell(1, 2))
    merged.text = "合并"
    table.cell(2, 0).text = "嵌套"
    table.cell(2, 1).add_table(rows=1, cols=1).cell(0, 0).text = "内层"
    document.add_heading("第七级", level=7)
    return saved(document)


def _parse(data: bytes, limits: ParseLimits | None = None) -> ParsedDocument:
    return DocxPlugin().parse(data, filename="a.docx", limits=limits or ParseLimits())


TABLE_TEXT = "\n".join(
    [
        "| 名称 | 说明 | 备注 |",
        "| --- | --- | --- |",
        "| a\\|b | 合并 |  |",  # 合并单元格只出现一次，行宽不足时补空
        "| 嵌套 | 内层 |  |",  # 嵌套表格的文字并进外层单元格
    ]
)


def test_docx_walks_body_in_order() -> None:
    doc = _parse(_sample())
    assert [(block.kind, block.text, block.level) for block in doc.blocks] == [
        (H, "总则", 1),
        (P, "第一段正文。\n段内换行", 0),
        (H, "中文样式名的标题", 2),
        (H, "继承大纲级别的标题", 3),
        (H, "段落自带大纲级别", 2),
        (P, "大纲级别是正文", 0),
        (LI, "列表样式", 0),
        (LI, "带编号的段落", 0),
        (P, "去掉编号的段落", 0),
        (TABLE, TABLE_TEXT, 0),
        (H, "第七级", 6),
    ]
    assert doc.page_count is None
    assert all(block.page is None for block in doc.blocks)


def test_docx_caption_styles_become_captions() -> None:
    """题注样式映射成图注：图片理解插回描述时并进标题行，表题分段时和表格同一段。"""
    document = docx.Document()
    document.add_paragraph("图 1 新建报销单页面", style="Caption")
    chinese = document.styles.add_style("题注", WD_STYLE_TYPE.PARAGRAPH)
    document.add_paragraph("表 1 审批人", style=chinese)
    derived = document.styles.add_style("图片标题", WD_STYLE_TYPE.PARAGRAPH)
    derived.base_style = document.styles["Caption"]
    document.add_paragraph("图 2 审批流程", style=derived)
    document.add_paragraph("普通正文。")
    doc = _parse(saved(document))
    assert [(block.kind, block.text) for block in doc.blocks] == [
        (BlockKind.CAPTION, "图 1 新建报销单页面"),
        (BlockKind.CAPTION, "表 1 审批人"),
        (BlockKind.CAPTION, "图 2 审批流程"),
        (P, "普通正文。"),
    ]


def test_docx_rejects_other_ooxml_formats() -> None:
    import openpyxl

    workbook = saved(openpyxl.Workbook())
    with pytest.raises(ParseError) as error:
        _parse(workbook)
    assert error.value.code is DocumentErrorCode.UNSUPPORTED_FILE_TYPE


def test_docx_checks_archive_before_parsing() -> None:
    bomb = with_entry(_sample(), "word/media/zeros.bin", bytes(4 * 1024 * 1024))
    with pytest.raises(ParseError) as error:
        _parse(bomb)
    assert error.value.code is DocumentErrorCode.ARCHIVE_BOMB


def test_docx_enforces_char_limit() -> None:
    with pytest.raises(ParseError) as error:
        _parse(_sample(), ParseLimits(max_chars=20))
    assert error.value.code is DocumentErrorCode.TEXT_TOO_LONG


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _append_run(paragraph: Paragraph, inner: str) -> None:
    """追加一个内容为给定 XML 的 run：python-docx 没有写 VML、mc:AlternateContent 的接口。"""
    paragraph._p.append(parse_xml(f"<w:r {_NS}>{inner}</w:r>"))


def _last_blip(document: Any) -> Any:
    return next(document.paragraphs[-1]._p.iter(qn("a:blip")))


def _figure_sample() -> bytes:
    document = docx.Document()
    document.add_paragraph("图前的段落")
    document.add_picture(io.BytesIO(CHART))  # 只有图的段落不出块
    document.add_paragraph("图文同段").add_run().add_picture(io.BytesIO(PHOTO))
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "表里有图"
    table.cell(0, 1).paragraphs[0].add_run().add_picture(io.BytesIO(ICON))
    document.add_picture(io.BytesIO(PHOTO))
    linked = _last_blip(document)
    del linked.attrib[qn("r:embed")]
    link_rid = document.part.relate_to("https://example.com/a.png", RT.IMAGE, is_external=True)
    linked.set(qn("r:link"), link_rid)
    document.add_picture(io.BytesIO(PHOTO))
    _last_blip(document).set(qn("r:embed"), "rId999")
    chart_rid, _ = document.part.get_or_add_image(io.BytesIO(CHART))
    photo_rid, _ = document.part.get_or_add_image(io.BytesIO(PHOTO))
    _append_run(
        document.add_paragraph(),
        f'<w:pict><v:shape><v:imagedata r:id="{chart_rid}"/></v:shape></w:pict>',
    )
    _append_run(
        document.add_paragraph(),
        '<mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><a:graphic><a:graphicData>'
        f'<a:blip r:embed="{photo_rid}"/></a:graphicData></a:graphic></w:drawing></mc:Choice>'
        f'<mc:Fallback><w:pict><v:shape><v:imagedata r:id="{photo_rid}"/></v:shape></w:pict>'
        "</mc:Fallback></mc:AlternateContent>",
    )
    _append_run(
        document.add_paragraph(),
        '<w:drawing><wp:inline><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org'
        '/drawingml/2006/chart"><c:chart r:id="rId500"/></a:graphicData></a:graphic></wp:inline>'
        "</w:drawing>",
    )
    document.add_paragraph("图后的段落")
    return saved(document)


def test_docx_registers_body_figures_after_their_block() -> None:
    doc = _parse(_figure_sample())
    assert [(block.kind, block.text) for block in doc.blocks if block.kind is P] == [
        (P, "图前的段落"),
        (P, "图文同段"),
        (P, "图后的段落"),
    ]
    assert [block.kind for block in doc.blocks] == [P, P, TABLE, P]
    assert doc.figures == (
        FigureNote(1, None, _digest(CHART), None),
        FigureNote(2, None, _digest(PHOTO), None),  # 和文字同段：排在这段之后
        FigureNote(3, None, _digest(ICON), FigureSkip.SMALL),  # 单元格里的图排在表格之后
        FigureNote(3, None, None, FigureSkip.LINKED),
        FigureNote(3, None, None, FigureSkip.BROKEN),
        FigureNote(3, None, _digest(CHART), None),  # VML
        FigureNote(3, None, _digest(PHOTO), None),  # mc:Choice 与 mc:Fallback 只算一处
    )  # 原生图表（c:chart）不登记


def test_docx_without_figures_reports_none_found() -> None:
    doc = _parse(_sample(), ParseLimits(figure_keep=5))
    assert doc.figures == ()
    assert doc.figure_images == {}


def test_docx_keeps_content_figure_images_only_when_asked() -> None:
    data = _figure_sample()
    plain = _parse(data)
    kept = _parse(data, ParseLimits(figure_keep=10))
    assert plain.figure_images == {}
    assert kept.blocks == plain.blocks
    assert kept.figures == plain.figures
    # ICON 是小图标不留；CHART、PHOTO 各出现两处，各留一份，按第一次出现的顺序
    assert kept.figure_images == {_digest(CHART): CHART, _digest(PHOTO): PHOTO}
    assert list(kept.figure_images) == [_digest(CHART), _digest(PHOTO)]
    assert _parse(data, ParseLimits(figure_keep=1)).figure_images == {_digest(CHART): CHART}
