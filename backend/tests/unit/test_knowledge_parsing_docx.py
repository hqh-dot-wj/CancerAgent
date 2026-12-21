"""K1 解析：docx 插件。"""

from __future__ import annotations

import docx
import pytest
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import BlockKind, ParsedDocument, ParseError, ParseLimits
from app.knowledge.ingest.parsing.plugins.docx import DocxPlugin
from tests.helpers.knowledge_parsing_samples import saved, with_entry

pytestmark = pytest.mark.unit

H, P, LI, TABLE = BlockKind.HEADING, BlockKind.PARAGRAPH, BlockKind.LIST_ITEM, BlockKind.TABLE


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
