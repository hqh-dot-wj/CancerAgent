"""入库清洗：字符统一、不可见字符、断行合并、代码与表格保留换行、页眉页脚。"""

from __future__ import annotations

import pytest

from app.knowledge.ingest.cleaning import clean, join_lines
from app.knowledge.ingest.parsing import Block, BlockKind

pytestmark = pytest.mark.unit


def texts(blocks: tuple[Block, ...]) -> list[str]:
    return [block.text for block in blocks]


def test_nfkc_and_invisible_characters() -> None:
    blocks = clean([Block(BlockKind.PARAGRAPH, "ＡＢＣ１２３\u3000安\u200b装\x00说明\ufeff")])
    assert texts(blocks) == ["ABC123 安装说明"]


def test_inline_whitespace_collapses_and_blank_blocks_drop() -> None:
    blocks = clean(
        [
            Block(BlockKind.PARAGRAPH, "  多个   空白\t\t合成一个  "),
            Block(BlockKind.PARAGRAPH, " \u200b \n\r\n "),
        ]
    )
    assert texts(blocks) == ["多个 空白 合成一个"]


def test_broken_lines_merge() -> None:
    blocks = clean(
        [
            Block(BlockKind.PARAGRAPH, "这是第一行\n接着第二行。\n新的一句"),
            Block(BlockKind.PARAGRAPH, "the quick\r\nbrown fox.\nNext sentence"),
            Block(BlockKind.PARAGRAPH, "版本 v2\n中文接在英文后"),
        ]
    )
    assert texts(blocks) == [
        "这是第一行接着第二行。\n新的一句",
        "the quick brown fox.\nNext sentence",
        "版本 v2 中文接在英文后",
    ]


def test_sentence_end_before_closing_quote_keeps_line_break() -> None:
    assert join_lines(["他说：“好了。”", "下一句"]) == "他说：“好了。”\n下一句"


def test_heading_joins_all_lines() -> None:
    blocks = clean(
        [
            Block(BlockKind.HEADING, "安装\n说明", level=1),
            Block(BlockKind.HEADING, "Getting\nStarted", level=2),
        ]
    )
    assert texts(blocks) == ["安装说明", "Getting Started"]
    assert [block.level for block in blocks] == [1, 2]


def test_code_keeps_indentation_and_skips_nfkc() -> None:
    code = "\n\n  def f():\n      return 'Ａ'   \n\n"
    assert texts(clean([Block(BlockKind.CODE, code)])) == ["  def f():\n      return 'Ａ'"]


def test_table_keeps_rows() -> None:
    table = "| 名称 | 说明 |\n| --- | --- |\n| ａ | 1 |"
    assert texts(clean([Block(BlockKind.TABLE, table)])) == [
        "| 名称 | 说明 |\n| --- | --- |\n| a | 1 |"
    ]


BODIES = ("甲方负责安装", "乙方负责验收", "丙方负责培训", "丁方负责维护", "戊方负责结算")


def paged(pages: int, *, header: str = "公司内部资料") -> list[Block]:
    blocks: list[Block] = []
    for page in range(1, pages + 1):
        body = BODIES[page - 1]
        blocks += [
            Block(BlockKind.PARAGRAPH, header, page=page),
            Block(BlockKind.HEADING, f"{body}章节", level=1, page=page),
            Block(BlockKind.PARAGRAPH, f"{body}的细节。\n{body}的补充。", page=page),
            Block(BlockKind.PARAGRAPH, f"{body}的结语。", page=page),
            Block(BlockKind.PARAGRAPH, f"第 {page} 页", page=page),
        ]
    return blocks


def test_repeated_page_edges_are_removed() -> None:
    blocks = clean(paged(4))
    remaining = "\n".join(texts(blocks))
    assert "公司内部资料" not in remaining
    assert "页" not in remaining
    for body in BODIES[:4]:
        assert f"{body}章节" in remaining
        assert f"{body}的细节。" in remaining
        assert f"{body}的结语。" in remaining
    assert all(block.page is not None for block in blocks)


def test_page_edges_kept_below_four_pages() -> None:
    remaining = texts(clean(paged(3)))
    assert remaining.count("公司内部资料") == 3
    assert "第 1 页" in remaining


def test_page_edges_need_half_of_pages() -> None:
    blocks = paged(5)
    # 只有 2 页（不到一半）出现的页眉不删
    blocks[0] = Block(BlockKind.PARAGRAPH, "仅前两页的提示", page=1)
    blocks[5] = Block(BlockKind.PARAGRAPH, "仅前两页的提示", page=2)
    for index in (10, 15, 20):
        blocks[index] = Block(
            BlockKind.PARAGRAPH, f"其他页眉{BODIES[index // 5]}", page=index // 5 + 1
        )
    remaining = texts(clean(blocks))
    assert remaining.count("仅前两页的提示") == 2


def test_table_rows_repeated_on_every_page_are_kept() -> None:
    blocks = [
        Block(BlockKind.TABLE, "| 表头 |\n| --- |\n| 值 |", page=page) for page in range(1, 6)
    ]
    assert len(clean(blocks)) == 5
