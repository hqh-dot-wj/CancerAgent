"""CSV / TSV 表格插件：按文本编码自动探测解码，每 50 行一组输出带重复表头的 Markdown 表格块。"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator, Sequence
from itertools import batched

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.ir import Block, BlockKind, ParsedDocument
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits, TextBudget
from app.knowledge.ingest.parsing.plugins.markdown import markdown_table
from app.knowledge.ingest.parsing.plugins.text import decode_text
from app.knowledge.ingest.parsing.registry import extension_of

__all__ = ["ROWS_PER_CSV_TABLE", "CsvPlugin"]

ROWS_PER_CSV_TABLE = 50
_SNIFF_CHARS = 8192
_CANDIDATE_DELIMITERS = ",;\t|"


def _detect_delimiter(sample: str, filename: str) -> str:
    if extension_of(filename) == ".tsv":
        return "\t"
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=_CANDIDATE_DELIMITERS)
        return str(dialect.delimiter)
    except csv.Error:
        return ","


class CsvPlugin:
    name = "csv"
    extensions = frozenset({".csv", ".tsv"})

    def matches(self, head: bytes) -> bool:
        return head.startswith(b"\xef\xbb\xbf") or b"\x00" not in head

    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument:
        budget = TextBudget(limits)
        text = decode_text(data).replace("\r\n", "\n").replace("\r", "\n")
        delimiter = _detect_delimiter(text[:_SNIFF_CHARS], filename)
        rows = _iter_rows(text, delimiter, max_cells=limits.max_chars)
        header = next(rows, None)
        if header is None:
            return ParsedDocument(blocks=(), page_count=None)
        blocks: list[Block] = []
        groups = batched(rows, ROWS_PER_CSV_TABLE, strict=False)
        blocks.append(_to_table_block(budget, header, next(groups, ())))
        for group in groups:
            blocks.append(_to_table_block(budget, header, group))
        return ParsedDocument(blocks=tuple(blocks), page_count=None)


def _iter_rows(text: str, delimiter: str, *, max_cells: int) -> Iterator[list[str]]:
    cells_seen = 0
    try:
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        for raw_row in reader:
            cells_seen += max(len(raw_row), 1)
            if cells_seen > max_cells:
                raise ParseError(DocumentErrorCode.TEXT_TOO_LONG, f"表格超过 {max_cells} 个单元格")
            cells = [cell.strip() for cell in raw_row]
            while cells and not cells[-1]:
                cells.pop()
            if cells:
                yield cells
    except csv.Error as exc:
        raise ParseError(DocumentErrorCode.PARSE_FAILED, "CSV 格式不合法") from exc


def _to_table_block(
    budget: TextBudget, header: Sequence[str], rows: Sequence[Sequence[str]]
) -> Block:
    width = max((len(row) for row in [header, *rows]), default=len(header))
    padded_header = [*header, *([""] * (width - len(header)))]
    padded_rows = [[*row, *([""] * (width - len(row)))] for row in rows]
    return Block(BlockKind.TABLE, budget.take(markdown_table([padded_header, *padded_rows])))
