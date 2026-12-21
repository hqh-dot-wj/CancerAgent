"""pptx 插件：每页幻灯片有标题就先出一个标题块，再按形状顺序出正文段落和表格。

page 是幻灯片序号（从 1 开始）；组合形状逐层展开；备注页不收。
"""

from __future__ import annotations

import io
import logging
from collections.abc import Iterable, Iterator

from pptx import Presentation
from pptx.shapes.autoshape import Shape
from pptx.shapes.base import BaseShape
from pptx.shapes.graphfrm import GraphicFrame
from pptx.shapes.group import GroupShape
from pptx.slide import Slide
from pptx.table import Table

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.ir import Block, BlockKind, ParsedDocument
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits, TextBudget
from app.knowledge.ingest.parsing.ooxml import check_archive, check_main_part, looks_like_package
from app.knowledge.ingest.parsing.plugins.markdown import markdown_table

__all__ = ["PptxPlugin"]

logger = logging.getLogger(__name__)

# 和 python-pptx 认的主部件类型一致：pptx、pptm
_MAIN_TYPES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
        "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
    }
)
_LINE_BREAK = "\v"  # python-pptx 把段内软回车写成垂直制表符


class PptxPlugin:
    name = "pptx"
    extensions = frozenset({".pptx"})

    def matches(self, head: bytes) -> bool:
        return looks_like_package(head)

    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument:
        _ = filename
        try:
            return _parse(data, limits)
        except ParseError:
            raise
        except Exception as exc:
            logger.warning("pptx 解析失败", exc_info=True)
            raise ParseError(DocumentErrorCode.PARSE_FAILED, "无法解析这个 pptx 文件") from exc


def _parse(data: bytes, limits: ParseLimits) -> ParsedDocument:
    check_archive(data, limits)
    check_main_part(data, _MAIN_TYPES)
    slides = Presentation(io.BytesIO(data)).slides
    count = len(slides)
    limits.check_pages(count)
    budget = TextBudget(limits)
    blocks: list[Block] = []
    for number, slide in enumerate(slides, start=1):
        blocks.extend(_slide_blocks(slide, number, budget))
    return ParsedDocument(blocks=tuple(blocks), page_count=count)


def _slide_blocks(slide: Slide, number: int, budget: TextBudget) -> Iterator[Block]:
    title = slide.shapes.title
    title_element = None
    if title is not None:
        title_element = title.element
        text = " ".join(title.text_frame.text.split())
        if text:
            yield Block(BlockKind.HEADING, budget.take(text), level=1, page=number)
    for shape in _flatten(slide.shapes):
        if shape.element is not title_element:
            yield from _shape_blocks(shape, number, budget)


def _flatten(shapes: Iterable[BaseShape]) -> Iterator[BaseShape]:
    """按文档顺序展开组合形状；用显式栈，层层嵌套也不会递归过深。"""
    pending: list[Iterator[BaseShape]] = [iter(shapes)]
    while pending:
        shape = next(pending[-1], None)
        if shape is None:
            pending.pop()
        elif isinstance(shape, GroupShape):
            pending.append(iter(shape.shapes))
        else:
            yield shape


def _shape_blocks(shape: BaseShape, number: int, budget: TextBudget) -> Iterator[Block]:
    if isinstance(shape, GraphicFrame) and shape.has_table:
        text = markdown_table(_table_rows(shape.table))
        if text:
            yield Block(BlockKind.TABLE, budget.take(text), page=number)
    elif isinstance(shape, Shape):
        for paragraph in shape.text_frame.paragraphs:
            text = paragraph.text.replace(_LINE_BREAK, "\n").strip()
            if text:
                yield Block(BlockKind.PARAGRAPH, budget.take(text), page=number)


def _table_rows(table: Table) -> list[list[str]]:
    rows = [[cell.text for cell in row.cells] for row in table.rows]
    return [row for row in rows if any(cell.strip() for cell in row)]
