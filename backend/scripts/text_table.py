"""命令行输出用的 Markdown 表格：按显示宽度补齐（中文占两格），贴进文档也能直接用。"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence

__all__ = ["display_width", "markdown_table"]

_WIDE = frozenset({"W", "F"})
_MIN_RULE = 3  # 分隔行至少三个短横


def display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in _WIDE else 1 for ch in text)


def _line(cells: Sequence[str], widths: Sequence[int]) -> str:
    pairs = zip(cells, widths, strict=True)
    padded = (cell + " " * (width - display_width(cell)) for cell, width in pairs)
    return "| " + " | ".join(padded) + " |"


def _column_width(table: Sequence[Sequence[str]], index: int) -> int:
    return max(_MIN_RULE, *(display_width(row[index]) for row in table))


def markdown_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    """单元格里的竖线转义；行宽不齐时补空单元格。"""
    count = max([len(headers), *(len(row) for row in rows)])
    escaped = [[cell.replace("|", "\\|") for cell in row] for row in (headers, *rows)]
    table = [row + [""] * (count - len(row)) for row in escaped]
    widths = [_column_width(table, index) for index in range(count)]
    rule = "| " + " | ".join("-" * width for width in widths) + " |"
    return "\n".join([_line(table[0], widths), rule, *(_line(row, widths) for row in table[1:])])
