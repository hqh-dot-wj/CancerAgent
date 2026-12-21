"""xlsx 插件：openpyxl 只读打开、只取公式的缓存值。

每个工作表出一个标题块，再按 50 行一组出表格块，每组都重复表头（工作表里第一个非空行）。
空工作表不出块；xlsx 没有页的概念。
"""

from __future__ import annotations

import io
import logging
from collections.abc import Iterator, Sequence
from itertools import batched
from typing import Any

from openpyxl import load_workbook

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.ir import Block, BlockKind, ParsedDocument
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits, TextBudget
from app.knowledge.ingest.parsing.ooxml import check_archive, check_main_part, looks_like_package
from app.knowledge.ingest.parsing.plugins.markdown import markdown_table

__all__ = ["ROWS_PER_TABLE", "XlsxPlugin"]

logger = logging.getLogger(__name__)

ROWS_PER_TABLE = 50
# 和 openpyxl 认的主部件类型一致：xlsx、xlsm、xltx、xltm
_MAIN_TYPES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        "application/vnd.ms-excel.sheet.macroEnabled.main+xml",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.template.main+xml",
        "application/vnd.ms-excel.template.macroEnabled.main+xml",
    }
)


class XlsxPlugin:
    name = "xlsx"
    extensions = frozenset({".xlsx"})

    def matches(self, head: bytes) -> bool:
        return looks_like_package(head)

    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument:
        _ = filename
        try:
            return _parse(data, limits)
        except ParseError:
            raise
        except Exception as exc:
            logger.warning("xlsx 解析失败", exc_info=True)
            raise ParseError(DocumentErrorCode.PARSE_FAILED, "无法解析这个 xlsx 文件") from exc


def _parse(data: bytes, limits: ParseLimits) -> ParsedDocument:
    check_archive(data, limits)
    check_main_part(data, _MAIN_TYPES)
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        reader = _SheetReader(limits)
        blocks = [block for sheet in workbook.worksheets for block in reader.blocks(sheet)]
    finally:
        workbook.close()
    return ParsedDocument(blocks=tuple(blocks), page_count=None)


class _SheetReader:
    def __init__(self, limits: ParseLimits) -> None:
        self._budget = TextBudget(limits)
        self._max_cells = limits.max_chars
        self._cells = 0

    def blocks(self, sheet: Any) -> Iterator[Block]:
        # 只读模式默认按 <dimension> 取范围，有的生成工具会写错；重置后按实际出现的单元格读
        sheet.reset_dimensions()
        rows = self._rows(sheet)
        header = next(rows, None)
        if header is None:
            return
        yield Block(BlockKind.HEADING, self._budget.take(str(sheet.title)), level=1)
        groups = batched(rows, ROWS_PER_TABLE, strict=False)
        yield self._table(header, next(groups, ()))  # 只有表头的工作表也出一张表
        for group in groups:
            yield self._table(header, group)

    def _rows(self, sheet: Any) -> Iterator[list[str]]:
        """非空行，去掉行尾的空单元格。"""
        for values in sheet.iter_rows(values_only=True):
            self._charge_cells(len(values))
            cells = [_cell_text(value) for value in values]
            while cells and not cells[-1]:
                cells.pop()
            if cells:
                yield cells

    def _charge_cells(self, count: int) -> None:
        """空单元格、空行也计数：只写了坐标的超大稀疏表照样会把解析拖死。"""
        self._cells += max(count, 1)
        if self._cells > self._max_cells:
            detail = f"表格超过 {self._max_cells} 个单元格"
            raise ParseError(DocumentErrorCode.TEXT_TOO_LONG, detail)

    def _table(self, header: list[str], rows: Sequence[list[str]]) -> Block:
        return Block(BlockKind.TABLE, self._budget.take(markdown_table([header, *rows])))


def _cell_text(value: object) -> str:
    return "" if value is None else str(value).strip()
