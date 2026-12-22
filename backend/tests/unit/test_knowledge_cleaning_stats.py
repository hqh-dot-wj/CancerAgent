"""清洗统计（knowledge-figures-v1.md 第 8.1、8.2 节）：去掉的字符、页眉页脚、水印、noise_high。"""

from __future__ import annotations

import pytest

from app.knowledge.ingest.cleaning import (
    NOISE_HIGH_RATIO,
    CleaningStats,
    clean,
    clean_with_stats,
    noise_warning,
)
from app.knowledge.ingest.parsing import Block, BlockKind

pytestmark = pytest.mark.unit

P = BlockKind.PARAGRAPH
HEADER = "示例证券 公司研究"
WATERMARK = "www.example-research.cn"
PAGES = 5
# 每页的正文各不相同：页码会被当成同一段文字，正文里不放数字
_BODY = ("甲", "乙", "丙", "丁", "戊")


def _page(number: int, *, watermark: bool) -> Block:
    word = _BODY[number - 1]
    lines = [HEADER, f"{word}页正文第一句。", f"{word}页正文第二句。"]
    if watermark:
        lines.insert(2, WATERMARK)
    lines += [f"{word}页正文第三句。", f"第 {number} 页 共 {PAGES} 页"]
    return Block(P, "\n".join(lines), page=number)


def _report() -> list[Block]:
    return [_page(number, watermark=number <= 3) for number in range(1, PAGES + 1)]


def _visible(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def test_blocks_are_the_same_as_clean() -> None:
    blocks = _report()
    cleaned, _ = clean_with_stats(blocks)
    assert cleaned == clean(blocks)


def test_page_edges_and_watermarks_are_counted() -> None:
    blocks = _report()
    cleaned, stats = clean_with_stats(blocks)
    joined = "\n".join(block.text for block in cleaned)
    assert HEADER not in joined
    assert WATERMARK not in joined
    assert "共 5 页" not in joined
    assert stats.page_edges == PAGES * 2  # 每页一行页眉、一行页脚
    assert stats.watermarks == 3
    assert stats.chars_in == sum(_visible(block.text) for block in blocks)
    removed = PAGES * _visible(HEADER) + 3 * len(WATERMARK)
    removed += sum(_visible(f"第 {number} 页 共 {PAGES} 页") for number in range(1, PAGES + 1))
    assert stats.chars_removed == removed


def test_whitespace_and_line_joins_are_not_noise() -> None:
    blocks = [
        Block(P, "  多个   空白\t\t合成一个  "),
        Block(P, "这是第一行\n接着第二行。"),
        Block(P, " \n\r\n "),
        Block(BlockKind.CODE, "def f():\n    return 1\n\n"),
    ]
    _, stats = clean_with_stats(blocks)
    assert stats.chars_removed == 0
    assert stats.page_edges == stats.watermarks == 0
    assert stats.chars_in == sum(_visible(block.text) for block in blocks)


def test_invisible_characters_count_as_removed() -> None:
    _, stats = clean_with_stats([Block(P, "安\u200b装\x00说明\ufeff")])
    assert stats == CleaningStats(chars_in=7, chars_removed=3)


def test_empty_input() -> None:
    cleaned, stats = clean_with_stats([])
    assert cleaned == ()
    assert stats == CleaningStats()
    assert stats.noise_ratio == 0.0
    assert noise_warning(stats) is None


def test_dump_is_the_parse_report_format() -> None:
    stats = CleaningStats(
        chars_in=13631, chars_removed=5264, page_edges=2, watermarks=1, boilerplate=3
    )
    assert stats.dump() == {
        "chars_in": 13631,
        "chars_removed": 5264,
        "page_edges": 2,
        "watermarks": 1,
        "boilerplate": 3,
    }


def test_boilerplate_lines_are_counted() -> None:
    blocks = [
        Block(P, "原创 示例科技 示例服务号 2026-12-01 09:30 发表于上海\n点击上方蓝字关注我们"),
        Block(P, "正文第一句。"),
        Block(P, "微信扫一扫\n关注该公众号"),
    ]
    cleaned, stats = clean_with_stats(blocks)
    assert [block.text for block in cleaned] == ["正文第一句。"]
    assert stats.boilerplate == 4
    assert stats.chars_removed == stats.chars_in - _visible("正文第一句。")


def test_figure_blocks_pass_through_and_are_not_counted() -> None:
    """图片描述在清洗之后才插回：FIGURE 块原样留着，清洗统计只算原文。"""
    figure = Block(BlockKind.FIGURE, "", page=2, figure="a" * 64)
    cleaned, stats = clean_with_stats([Block(P, "正文。", page=1), figure])
    assert cleaned == (Block(P, "正文。", page=1), figure)
    assert stats == CleaningStats(chars_in=3)


@pytest.mark.parametrize(
    ("removed", "warning"),
    [
        (0, None),
        (300, None),
        (301, "noise_high:30"),
        (386, "noise_high:39"),
        (1000, "noise_high:100"),
    ],
)
def test_noise_warning_above_threshold(removed: int, warning: str | None) -> None:
    stats = CleaningStats(chars_in=1000, chars_removed=removed)
    assert noise_warning(stats) == warning
    assert (warning is not None) == (stats.noise_ratio > NOISE_HIGH_RATIO)


def test_noisy_document_triggers_warning() -> None:
    """页眉页脚占了大半的短页：清洗去掉的字符超过 30%。"""
    blocks = [
        Block(P, f"{HEADER}示例证券研究所\n短句。\n第 {number} 页 共 {PAGES} 页", page=number)
        for number in range(1, PAGES + 1)
    ]
    _, stats = clean_with_stats(blocks)
    assert stats.noise_ratio > NOISE_HIGH_RATIO
    warning = noise_warning(stats)
    assert warning == f"noise_high:{round(stats.noise_ratio * 100)}"
