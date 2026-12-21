"""pptx 插件：每页幻灯片有标题就先出一个标题块，再按形状顺序出正文段落和表格。

page 是幻灯片序号（从 1 开始）；组合形状逐层展开；备注页不收。
图片形状（含占位符里的图片）按形状顺序登记，排在它之前已出的块之后；原生图表不登记。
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
from pptx.shapes.picture import Picture
from pptx.slide import Slide
from pptx.table import Table

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.figures import FigureCollector
from app.knowledge.ingest.parsing.ir import Block, BlockKind, FigureSkip, ParsedDocument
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
    reader = _SlideReader(limits)
    for number, slide in enumerate(slides, start=1):
        reader.read(slide, number)
    return ParsedDocument(
        blocks=tuple(reader.blocks),
        page_count=count,
        figures=reader.figures.finish(),
        figure_images=reader.figures.kept_images(),
    )


class _SlideReader:
    """逐页收文字块，同时登记图片：position 是登记时已收的块数。"""

    def __init__(self, limits: ParseLimits) -> None:
        self._budget = TextBudget(limits)
        self.blocks: list[Block] = []
        self.figures = FigureCollector(limits)

    def read(self, slide: Slide, number: int) -> None:
        title = slide.shapes.title
        title_element = None
        if title is not None:
            title_element = title.element
            text = " ".join(title.text_frame.text.split())
            if text:
                heading = Block(BlockKind.HEADING, self._budget.take(text), level=1, page=number)
                self.blocks.append(heading)
        for shape in _flatten(slide.shapes):
            if shape.element is not title_element:
                self.blocks.extend(_shape_blocks(shape, number, self._budget))
                if isinstance(shape, Picture):
                    self._add_picture(shape, number)

    def _add_picture(self, shape: Picture, number: int) -> None:
        position = len(self.blocks)
        try:
            blob = shape.image.blob
        except ValueError:  # 只有 r:link，或关系指向文件外：外链图片
            self.figures.add_skipped(FigureSkip.LINKED, position=position, page=number)
        except (KeyError, AttributeError):  # 关系 id 找不到，或指向的不是图片部件
            self.figures.add_skipped(FigureSkip.BROKEN, position=position, page=number)
        else:
            self.figures.add_image(bytes(blob), position=position, page=number)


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
