"""K1 解析：xlsx 插件。"""

from __future__ import annotations

from datetime import datetime

import openpyxl
import pytest

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import BlockKind, ParsedDocument, ParseError, ParseLimits
from app.knowledge.ingest.parsing.plugins.xlsx import ROWS_PER_TABLE, XlsxPlugin
from tests.helpers.knowledge_parsing_samples import saved

pytestmark = pytest.mark.unit

H, TABLE = BlockKind.HEADING, BlockKind.TABLE
HEADER = "| 名称 | 数量 | 日期 |\n| --- | --- | --- |"
DATA_ROWS = 120


def _sample() -> bytes:
    workbook = openpyxl.Workbook()
    sales = workbook.active
    assert sales is not None
    sales.title = "销售"
    sales.append(["名称", "数量", "日期"])
    sales.append([None, None, None])
    for index in range(1, DATA_ROWS + 1):
        sales.append([f"商品{index}", index, datetime(2024, 1, 2, 3, 4) if index == 1 else None])
    sales.append(["合计", "=SUM(B3:B122)"])
    workbook.create_sheet("空表")
    notes = workbook.create_sheet("说明")
    notes.append(["  只有表头  "])
    return saved(workbook)


def _parse(data: bytes, limits: ParseLimits | None = None) -> ParsedDocument:
    return XlsxPlugin().parse(data, filename="a.xlsx", limits=limits or ParseLimits())


def _rows(first: int, last: int) -> str:
    return "\n".join(f"| 商品{index} | {index} |  |" for index in range(first, last + 1))


def test_xlsx_sheet_heading_then_tables_of_fifty_rows() -> None:
    doc = _parse(_sample())
    assert ROWS_PER_TABLE == 50
    first_row = "| 商品1 | 1 | 2024-01-02 03:04:00 |"
    assert [(block.kind, block.text, block.level) for block in doc.blocks] == [
        (H, "销售", 1),
        (TABLE, f"{HEADER}\n{first_row}\n{_rows(2, 50)}", 0),
        (TABLE, f"{HEADER}\n{_rows(51, 100)}", 0),
        # 公式只取缓存值：openpyxl 写出的文件没有缓存值，这一格为空
        (TABLE, f"{HEADER}\n{_rows(101, 120)}\n| 合计 |  |  |", 0),
        (H, "说明", 1),
        (TABLE, "| 只有表头 |\n| --- |", 0),
    ]
    assert doc.page_count is None


def test_xlsx_counts_empty_cells_against_limit() -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.cell(row=1, column=1, value="x")
    sheet.cell(row=2, column=5000, value="远处")
    data = saved(workbook)
    assert [block.kind for block in _parse(data).blocks] == [H, TABLE]
    with pytest.raises(ParseError) as error:
        _parse(data, ParseLimits(max_chars=1000))
    assert error.value.code is DocumentErrorCode.TEXT_TOO_LONG


def test_xlsx_enforces_char_limit() -> None:
    with pytest.raises(ParseError) as error:
        _parse(_sample(), ParseLimits(max_chars=200))
    assert error.value.code is DocumentErrorCode.TEXT_TOO_LONG
