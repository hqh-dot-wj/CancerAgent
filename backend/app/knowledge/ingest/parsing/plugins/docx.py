"""docx 插件：按正文顺序遍历段落和表格。

样式名 Heading N、标题 N，或大纲级别（段落自带的，或沿样式继承链找到的）映射为标题；
List、列表开头的样式和带编号的段落映射为列表项；表格转成 Markdown。docx 没有页的概念。
"""

from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass
from typing import Any

import docx
from docx.styles.style import ParagraphStyle
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.ir import MAX_HEADING_LEVEL, Block, BlockKind, ParsedDocument
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits, TextBudget
from app.knowledge.ingest.parsing.ooxml import check_archive, check_main_part, looks_like_package
from app.knowledge.ingest.parsing.plugins.markdown import markdown_table

__all__ = ["DocxPlugin"]

logger = logging.getLogger(__name__)

# python-docx 只认这一种主部件类型（.docm、.dotx 它都拒绝）
_MAIN_TYPES = frozenset(
    {"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"}
)
_HEADING_STYLE = re.compile(r"^(?:heading|标题)\s*(\d{1,2})$", re.IGNORECASE)
_LIST_STYLE_PREFIXES = ("list", "列表")
_OUTLINE_BODY = 9  # w:outlineLvl 取 0–8 时是标题 1–9，9 表示正文
_NUMBERED = "./w:pPr/w:numPr/w:numId[@w:val!='0']"  # numId 为 0 表示去掉了编号
_MAX_STYLE_DEPTH = 16  # 沿 basedOn 最多往上找这么多层，防样式互相继承成环


@dataclass(frozen=True, slots=True)
class _StyleInfo:
    heading: int  # 0 表示不是标题
    is_list: bool


class DocxPlugin:
    name = "docx"
    extensions = frozenset({".docx"})

    def matches(self, head: bytes) -> bool:
        return looks_like_package(head)

    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument:
        _ = filename
        try:
            return _parse(data, limits)
        except ParseError:
            raise
        except Exception as exc:
            logger.warning("docx 解析失败", exc_info=True)
            raise ParseError(DocumentErrorCode.PARSE_FAILED, "无法解析这个 docx 文件") from exc


def _parse(data: bytes, limits: ParseLimits) -> ParsedDocument:
    check_archive(data, limits)
    check_main_part(data, _MAIN_TYPES)
    document = docx.Document(io.BytesIO(data))
    budget = TextBudget(limits)
    styles = _Styles()
    blocks: list[Block] = []
    for item in document.iter_inner_content():
        block = _paragraph_block(item, styles) if isinstance(item, Paragraph) else _table(item)
        if block is not None:
            budget.take(block.text)
            blocks.append(block)
    return ParsedDocument(blocks=tuple(blocks), page_count=None)


class _Styles:
    """按样式 id 缓存判断结果：一个样式常被成百上千个段落引用，继承链不必每次都走。"""

    def __init__(self) -> None:
        self._cache: dict[str | None, _StyleInfo] = {}

    def info(self, style: ParagraphStyle | None) -> _StyleInfo:
        key = style.style_id if style is not None else None
        cached = self._cache.get(key)
        if cached is None:
            cached = self._cache[key] = _classify(style)
        return cached


def _paragraph_block(paragraph: Paragraph, styles: _Styles) -> Block | None:
    text = paragraph.text.strip()
    if not text:
        return None
    info = styles.info(paragraph.style)
    level = _outline_level(paragraph._p) or info.heading
    if level:
        return Block(BlockKind.HEADING, " ".join(text.split()), level=level)
    if info.is_list or paragraph._p.xpath(_NUMBERED):
        return Block(BlockKind.LIST_ITEM, text)
    return Block(BlockKind.PARAGRAPH, text)


def _classify(style: ParagraphStyle | None) -> _StyleInfo:
    if style is None:
        return _StyleInfo(heading=0, is_list=False)
    name = str(style.name or "").strip()
    match = _HEADING_STYLE.match(name)
    heading = min(int(match.group(1)), MAX_HEADING_LEVEL) if match else _inherited_outline(style)
    return _StyleInfo(heading=heading, is_list=name.casefold().startswith(_LIST_STYLE_PREFIXES))


def _inherited_outline(style: ParagraphStyle) -> int:
    """样式自己没写大纲级别时沿 basedOn 往上找，例如基于「标题 2」的自定义样式。"""
    current: Any = style
    for _ in range(_MAX_STYLE_DEPTH):
        if current is None:
            return 0
        level = _outline_level(current.element)
        if level is not None:
            return level
        current = current.base_style
    return 0


def _outline_level(element: Any) -> int | None:
    """w:outlineLvl 的 0–8 映射为标题 1–6（超过 6 级按 6 级）；正文或写错时为 0，没写时为 None。"""
    values = element.xpath("./w:pPr/w:outlineLvl/@w:val")
    if not values:
        return None
    try:
        value = int(values[0])
    except ValueError:
        return 0
    return min(value + 1, MAX_HEADING_LEVEL) if 0 <= value < _OUTLINE_BODY else 0


def _table(table: Table) -> Block | None:
    rows = [[_cell_text(cell, table) for cell in row.tc_lst] for row in table._tbl.tr_lst]
    text = markdown_table([row for row in rows if any(row)])
    return Block(BlockKind.TABLE, text) if text else None


def _cell_text(cell: Any, table: Table) -> str:
    """单元格里全部段落（含嵌套表格）的文字。不展开合并单元格：gridSpan 可能被写成天文数字。"""
    return " ".join(Paragraph(p, table).text for p in cell.xpath(".//w:p"))
