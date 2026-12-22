"""PDF 文本层里的编号标题（docs/design/knowledge-figures-v1.md 第 8.4 节）。纯函数。

PDF 的文本层只有一行一行的字，没有标题信息：标题行和上下行成了同一段，清洗时又被当成断行
接起来（「…的领跑者一、公司概况示例医疗成立于…」），段落的标题路径都是空的。这里按编号认出
标题行，单独成标题块：「第一章」「第一节」「一、」「（一）」「1.1」「1.1.1」。

层级按文档里出现过的编号种类排：只有「一、」「1.1」的文档，「一、」是 1 级、「1.1」是 2 级；
另有「第一章」时，「一、」往下排一级。

规则保守，宁可漏认：
- 一行不超过 HEADING_MAX_CHARS 个字；有句内标点（，。；！？）、以冒号结尾的不算；
- 编号后面要有汉字或字母开头的标题文字（「第一章」「第一节」可以单独成行）；
- 只有一级的阿拉伯数字编号（「1.」「2、」）不认，和有序列表分不开；
- 「2.5 亿元」这类数字开头的行：编号后面紧跟单位的不算；
- 目录行（带引导点，或以页码结尾）、表格行（标题文字里有两个连着的数）不算。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from enum import IntEnum

from app.knowledge.ingest.parsing.ir import MAX_HEADING_LEVEL, Block

__all__ = [
    "HEADING_MAX_CHARS",
    "NumberKind",
    "heading_levels",
    "numbered_kind",
    "split_numbered_headings",
    "with_heading_levels",
]

HEADING_MAX_CHARS = 40


class NumberKind(IntEnum):
    """编号的种类，按惯常的层级从高到低排。"""

    CHAPTER = 1  # 第一章、第一篇、第一部分
    SECTION = 2  # 第一节
    HAN = 3  # 一、
    HAN_PAREN = 4  # （一）
    DOTTED_2 = 5  # 1.1
    DOTTED_3 = 6  # 1.1.1
    DOTTED_4 = 7  # 1.1.1.1


_HAN_DIGITS = "一二三四五六七八九十百零〇两"
_DOT = "[.．]"
_PREFIXES: tuple[tuple[re.Pattern[str], NumberKind], ...] = (
    (re.compile(rf"第[{_HAN_DIGITS}\d]{{1,5}}(?:章|篇|部分?)"), NumberKind.CHAPTER),
    (re.compile(rf"第[{_HAN_DIGITS}\d]{{1,5}}节"), NumberKind.SECTION),
    (re.compile(rf"[{_HAN_DIGITS}]{{1,3}}(?:、|{_DOT})"), NumberKind.HAN),
    (re.compile(rf"[（(][{_HAN_DIGITS}]{{1,3}}[)）]"), NumberKind.HAN_PAREN),
)
# 两到四级的阿拉伯数字编号；后面不能再跟点或数字（1.1.2023 不是编号）
_DOTTED = re.compile(rf"\d{{1,2}}(?:{_DOT}\d{{1,2}}){{1,3}}(?![.．\d])")
_STANDALONE = frozenset({NumberKind.CHAPTER, NumberKind.SECTION})  # 编号本身就能当标题
_SENTENCE_MARKS = re.compile(r"[，,。；;！!？?]")
_LEAD_IN_END = ("：", ":")
_TITLE_START = re.compile(r"[^\W\d_]")  # 汉字或字母
# 数字后面紧跟的单位：「2.5 亿元」「1.5 倍」是数，不是编号
_UNITS = frozenset("亿万千百元角分%‰倍个年月日天时秒人次家台件只股手吨米克升斤岁位项条篇页张")
_TOC_LEADER = re.compile(r"[.．·・_]{3,}|[…‥]{2,}")
_TRAILING_PAGE = re.compile(r"\s\d{1,4}$")
_TWO_NUMBERS = re.compile(r"\d\s+[-+]?\d")


def _prefix(line: str) -> tuple[NumberKind, int] | None:
    """行首的编号：(种类, 编号的长度)。"""
    for pattern, kind in _PREFIXES:
        match = pattern.match(line)
        if match:
            return kind, match.end()
    match = _DOTTED.match(line)
    if match is None:
        return None
    levels = len(re.split(_DOT, match.group()))
    return NumberKind(NumberKind.DOTTED_2 + levels - 2), match.end()


def _is_title(title: str, kind: NumberKind) -> bool:
    if not title:
        return kind in _STANDALONE
    if not _TITLE_START.match(title) or _TWO_NUMBERS.search(title):
        return False
    return kind < NumberKind.DOTTED_2 or title[0] not in _UNITS


def numbered_kind(line: str) -> NumberKind | None:
    """这一行是编号标题时给出编号种类，否则为 None。line 已去掉首尾空白。"""
    if len(line) > HEADING_MAX_CHARS or _SENTENCE_MARKS.search(line):
        return None
    if line.endswith(_LEAD_IN_END) or _TOC_LEADER.search(line) or _TRAILING_PAGE.search(line):
        return None
    found = _prefix(line)
    if found is None:
        return None
    kind, end = found
    return kind if _is_title(line[end:].strip(), kind) else None


def split_numbered_headings(text: str) -> list[tuple[NumberKind | None, str]]:
    """一段文字拆成 (编号种类, 文字)：标题行单独一项，其余相邻的行原样（带换行）合成一项。"""
    pieces: list[tuple[NumberKind | None, str]] = []
    body: list[str] = []
    for line in text.split("\n"):
        kind = numbered_kind(line.strip())
        if kind is None:
            body.append(line)
            continue
        if body:
            pieces.append((None, "\n".join(body)))
            body = []
        pieces.append((kind, line.strip()))
    if body:
        pieces.append((None, "\n".join(body)))
    return [(kind, piece) for kind, piece in pieces if piece.strip()]


def heading_levels(kinds: Iterable[NumberKind], *, top: int = 1) -> dict[NumberKind, int]:
    """出现过的编号种类按层级排，依次是 top、top+1……级，超过 6 级的都算 6 级。

    幻灯片式 PDF 的页标题占了 1 级（slides.py），编号标题从 2 级排起。
    """
    ranked = sorted(set(kinds))
    return {kind: min(rank, MAX_HEADING_LEVEL) for rank, kind in enumerate(ranked, start=top)}


def with_heading_levels(
    blocks: Sequence[Block], numbered: Mapping[int, NumberKind], *, top: int = 1
) -> list[Block]:
    """numbered 是编号标题块的下标 → 编号种类：全部页读完后，按 heading_levels 填上层级。"""
    levels = heading_levels(numbered.values(), top=top)
    return [
        replace(block, level=levels[numbered[index]]) if index in numbered else block
        for index, block in enumerate(blocks)
    ]
