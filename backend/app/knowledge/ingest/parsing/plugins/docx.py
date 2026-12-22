"""docx 插件：按正文顺序遍历段落和表格。

样式名 Heading N、标题 N，或大纲级别（段落自带的，或沿样式继承链找到的）映射为标题；
题注样式（Caption、题注，或基于它的自定义样式）映射为图注；List、列表开头的样式和带编号的
段落映射为列表项；表格转成 Markdown。docx 没有页的概念。
图注映射成 CAPTION 之后，图片理解插回描述时并进「[图] 标题」那一行，不再单独成一行；
紧挨在表格前的图注（表题）分段时和表格同一段。
正文里的图片（DrawingML 的 a:blip、VML 的 v:imagedata）按关系找到包里的文件登记，
排在所在段落或表格的块之后；Word 原生图表不是图片，不登记。
"""

from __future__ import annotations

import io
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import docx
from docx.oxml.ns import qn
from docx.styles.style import ParagraphStyle
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.figures import FigureCollector
from app.knowledge.ingest.parsing.ir import (
    MAX_HEADING_LEVEL,
    Block,
    BlockKind,
    FigureNote,
    FigureSkip,
    ParsedDocument,
)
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
# Word 内置的题注样式 w:name 是 caption（中文界面显示「题注」），python-docx 报成 Caption
_CAPTION_STYLES = frozenset({"caption", "题注"})
_OUTLINE_BODY = 9  # w:outlineLvl 取 0–8 时是标题 1–9，9 表示正文
_NUMBERED = "./w:pPr/w:numPr/w:numId[@w:val!='0']"  # numId 为 0 表示去掉了编号
_MAX_STYLE_DEPTH = 16  # 沿 basedOn 最多往上找这么多层，防样式互相继承成环
# python-docx 的命名空间表里没有 v（VML）和 mc（标记兼容），这两个直接写全名
_BLIP = qn("a:blip")
_IMAGEDATA = "{urn:schemas-microsoft-com:vml}imagedata"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_EMBED, _LINK = qn("r:embed"), qn("r:link")
# v:imagedata 一般写 r:id，也有生成器写 o:relid
_VML_REL_ATTRS = (qn("r:id"), "{urn:schemas-microsoft-com:office:office}relid")


@dataclass(frozen=True, slots=True)
class _StyleInfo:
    heading: int  # 0 表示不是标题
    is_list: bool
    is_caption: bool = False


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
    figures = _Figures(document.part.rels, limits)
    blocks: list[Block] = []
    for item in document.iter_inner_content():
        block = _paragraph_block(item, styles) if isinstance(item, Paragraph) else _table(item)
        if block is not None:
            budget.take(block.text)
            blocks.append(block)
        figures.scan(item._element, position=len(blocks))
    return ParsedDocument(
        blocks=tuple(blocks),
        page_count=None,
        figures=figures.finish(),
        figure_images=figures.kept_images(),
    )


class _Figures:
    """正文里的图片引用：按关系 id 取到包里的图片文件，交给 FigureCollector。"""

    def __init__(self, rels: Mapping[str, Any], limits: ParseLimits) -> None:
        self._rels = rels
        self._collector = FigureCollector(limits)

    def scan(self, element: Any, *, position: int) -> None:
        """element 是一个段落或一张表格（含单元格和嵌套表格）。"""
        for node in element.iter(_BLIP, _IMAGEDATA):
            # mc:Fallback 里是同一张图给旧版 Word 的另一种写法，只认 mc:Choice 那份
            if next(node.iterancestors(_FALLBACK), None) is not None:
                continue
            found = self._resolve(node)
            if isinstance(found, FigureSkip):
                self._collector.add_skipped(found, position=position)
            else:
                self._collector.add_image(found, position=position)

    def _resolve(self, node: Any) -> bytes | FigureSkip:
        if node.tag == _BLIP:
            rid = node.get(_EMBED)
            if not rid:  # 只有 r:link：图片在文件外
                return FigureSkip.LINKED if node.get(_LINK) else FigureSkip.BROKEN
        else:
            rid = next((node.get(name) for name in _VML_REL_ATTRS if node.get(name)), None)
        rel = self._rels.get(rid) if rid else None
        if rel is None:
            return FigureSkip.BROKEN
        if rel.is_external:
            return FigureSkip.LINKED
        return bytes(rel.target_part.blob)

    def finish(self) -> tuple[FigureNote, ...]:
        return self._collector.finish()

    def kept_images(self) -> dict[str, bytes]:
        return self._collector.kept_images()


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
    if info.is_caption:
        return Block(BlockKind.CAPTION, text)
    if info.is_list or paragraph._p.xpath(_NUMBERED):
        return Block(BlockKind.LIST_ITEM, text)
    return Block(BlockKind.PARAGRAPH, text)


def _classify(style: ParagraphStyle | None) -> _StyleInfo:
    if style is None:
        return _StyleInfo(heading=0, is_list=False)
    name = str(style.name or "").strip()
    match = _HEADING_STYLE.match(name)
    heading = min(int(match.group(1)), MAX_HEADING_LEVEL) if match else _inherited_outline(style)
    is_list = name.casefold().startswith(_LIST_STYLE_PREFIXES)
    return _StyleInfo(heading=heading, is_list=is_list, is_caption=_is_caption(style))


def _is_caption(style: ParagraphStyle) -> bool:
    """样式本身或沿 basedOn 往上是题注样式，例如基于「题注」的「图片标题」。"""
    current: Any = style
    for _ in range(_MAX_STYLE_DEPTH):
        if current is None:
            return False
        if str(current.name or "").strip().casefold() in _CAPTION_STYLES:
            return True
        current = current.base_style
    return False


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
