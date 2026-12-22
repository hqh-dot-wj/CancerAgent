"""句子切分与装箱（docs/design/knowledge-v1.md 第 5 节），分段、分块共用。纯计算。

- split_sentences：在句末切开，各句首尾相接就是原文；
- pack：把句子（或行）按顺序装进不超过上限的块，相邻块可以重叠几句，末块太短时从前一块挪句子；
- split_table：表格按行切，每段都重复表头；表格段开头的说明行（表题、引导语）和表头一起重复。
"""

from __future__ import annotations

import re
from collections.abc import Sequence

__all__ = ["pack", "split_sentences", "split_table"]

# 句末：中文的 。！？； 直接断开；英文的 .!?; 后面要跟空白、文末或非 ASCII 字符（NFKC 之后
# 中文的全角 ！？； 已经变成半角，紧跟汉字），这样 3.14、example.com 不会被切开；换行一律断开。
# 句末标点后面的右引号、右括号跟着前一句走。
_CLOSERS = "”’」』）)\\]】》\"'"
_SENTENCE_END = re.compile(
    rf"(?:[。！？；]+[{_CLOSERS}]*|[.!?;]+[{_CLOSERS}]*(?=\s|$|[^\x00-\x7f]))\s*|\n\s*"
)
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_CELL_SEPARATOR = "|"


def split_sentences(text: str) -> list[str]:
    """切成句子，每句带着自己后面的空白：各句首尾相接就是原文。"""
    sentences: list[str] = []
    start = 0
    for match in _SENTENCE_END.finditer(text):
        sentences.append(text[start : match.end()])
        start = match.end()
    if start < len(text):
        sentences.append(text[start:])
    return sentences


def _hard_cut(piece: str, limit: int) -> list[str]:
    """单句超长时按长度硬切。"""
    if len(piece) <= limit:
        return [piece]
    return [piece[offset : offset + limit] for offset in range(0, len(piece), limit)]


def _overlap_start(
    sizes: Sequence[int], start: int, end: int, incoming: int, *, overlap: int, max_chars: int
) -> int:
    """下一块从哪一句开始：最多带上一块末尾 overlap 句，不整块照搬，带上之后也不能超长。"""
    begin = max(start + 1, end - overlap)
    while begin < end and sum(sizes[begin:end]) + incoming > max_chars:
        begin += 1
    return begin


def _ranges(sizes: Sequence[int], *, max_chars: int, overlap: int) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    start = size = 0
    for index, length in enumerate(sizes):
        if index > start and size + length > max_chars:
            ranges.append((start, index))
            start = _overlap_start(
                sizes, start, index, length, overlap=overlap, max_chars=max_chars
            )
            size = sum(sizes[start:index])
        size += length
    if start < len(sizes):
        ranges.append((start, len(sizes)))
    return ranges


def _rebalance_tail(
    ranges: list[tuple[int, int]],
    sizes: Sequence[int],
    *,
    min_chars: int,
    max_chars: int,
    overlap: int,
) -> list[tuple[int, int]]:
    """贪心装填时最后一块可能很短：把前一块末尾的句子挪给它，直到它不短于 min_chars。

    挪动后两块都不能超过 max_chars，前一块也不能短于 min_chars；做不到就保持原样（下限尽量满足）。
    最后一块照样带上前一块末尾 overlap 句。
    """
    if len(ranges) <= 1 or min_chars <= 0:
        return ranges
    *rest, (head, split), (tail_start, end) = ranges
    if sum(sizes[tail_start:end]) >= min_chars:
        return ranges
    for cut in range(split - 1, head, -1):
        begin = max(head + 1, cut - overlap)
        while begin < cut and sum(sizes[begin:end]) > max_chars:
            begin += 1
        tail = sum(sizes[begin:end])
        if tail > max_chars or sum(sizes[head:cut]) < min_chars:
            break
        if tail >= min_chars:
            return [*rest, (head, cut), (begin, end)]
    return ranges


def pack(
    pieces: Sequence[str], *, max_chars: int, min_chars: int = 0, overlap: int = 0
) -> list[str]:
    """把句子（或行）按顺序装进不超过 max_chars 的块，返回未去首尾空白的块文本。"""
    cut = [part for piece in pieces for part in _hard_cut(piece, max_chars)]
    sizes = [len(part) for part in cut]
    ranges = _ranges(sizes, max_chars=max_chars, overlap=overlap)
    ranges = _rebalance_tail(
        ranges, sizes, min_chars=min_chars, max_chars=max_chars, overlap=overlap
    )
    return ["".join(cut[start:end]) for start, end in ranges]


def _lead_lines(lines: Sequence[str]) -> int:
    """表格前面不含竖线的行：并进表格段的表题、引导语（chunking 的短段合并）。

    只数到第一行表格为止；整段都没有竖线（不是 Markdown 表格）时不算说明行，按普通行切。
    """
    lead = next((i for i, line in enumerate(lines) if _CELL_SEPARATOR in line), None)
    return lead or 0


def _header_rows(lines: Sequence[str]) -> int:
    """Markdown 表格的表头是第一行加分隔行；没有分隔行时只算第一行。"""
    has_separator = len(lines) > 1 and _TABLE_SEPARATOR.match(lines[1]) is not None
    return 2 if has_separator else 1


def split_table(text: str, max_chars: int, *, overlap: int = 0, min_chars: int = 0) -> list[str]:
    """表格按行切，每段都重复表头。表头占了一半以上的篇幅时只按行切，不再重复表头。

    表头之前的说明行（表题、引导语）算在表头里一起重复：每段检索块都知道这是哪张表。
    """
    if len(text) <= max_chars:
        return [text]
    lines = text.split("\n")
    lead = _lead_lines(lines)
    header_rows = lead + _header_rows(lines[lead:])
    header = "\n".join(lines[:header_rows])
    rows = [line + "\n" for line in lines[header_rows:]]
    budget = max_chars - len(header) - 1
    if not rows or budget * 2 < max_chars:
        all_rows = [line + "\n" for line in lines]
        packed = pack(all_rows, max_chars=max_chars, min_chars=min_chars, overlap=overlap)
        return [piece.strip("\n") for piece in packed if piece.strip()]
    packed = pack(rows, max_chars=budget, min_chars=min_chars, overlap=overlap)
    return [header + "\n" + piece.strip("\n") for piece in packed if piece.strip()]
