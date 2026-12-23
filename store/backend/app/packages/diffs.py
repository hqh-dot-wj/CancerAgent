"""两段文本逐行的差异（docs/design/store-v1.md 4.7）。

内容是不受信的，difflib 最坏情况下的耗时比行数的平方还多，所以先去掉两头相同的行，剩下的还超过上限
就不比较。
"""

from __future__ import annotations

import io
from collections.abc import Iterable, Iterator, Sequence
from difflib import SequenceMatcher
from itertools import chain, islice, takewhile

from app.packages.schemas import DiffLine, DiffLineKind

CONTEXT_LINES = 3
COMPARE_MAX_LINES = 2000
_LINE_ENDINGS = "\r\n"

type _Opcode = tuple[str, int, int, int, int]


def split_lines(text: str) -> list[str]:
    r"""按 \n、\r\n、\r 分行，和 Python 数行号的办法一样。行尾留着：只改了换行符也是改动。"""
    return list(io.StringIO(text, newline=""))


def _same_from_start(old: Iterable[str], new: Iterable[str]) -> int:
    pairs = zip(old, new, strict=False)
    return sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], pairs))


def _opcode_lines(
    opcode: _Opcode, old: Sequence[str], new: Sequence[str], skipped: int
) -> Iterator[DiffLine]:
    """skipped 是两边开头去掉的行数，行号要加回来。"""
    tag, old_from, old_to, new_from, new_to = opcode
    first = skipped + 1
    if tag == "equal":
        for offset, line in enumerate(old[old_from:old_to]):
            yield DiffLine(
                kind=DiffLineKind.CONTEXT,
                old_line=first + old_from + offset,
                new_line=first + new_from + offset,
                text=line.rstrip(_LINE_ENDINGS),
            )
        return
    for number, line in enumerate(old[old_from:old_to], start=first + old_from):
        text = line.rstrip(_LINE_ENDINGS)
        yield DiffLine(kind=DiffLineKind.REMOVED, old_line=number, new_line=None, text=text)
    for number, line in enumerate(new[new_from:new_to], start=first + new_from):
        text = line.rstrip(_LINE_ENDINGS)
        yield DiffLine(kind=DiffLineKind.ADDED, old_line=None, new_line=number, text=text)


def diff_lines(old_text: str, new_text: str) -> list[DiffLine] | None:
    """改动的行和上下各 CONTEXT_LINES 行，没有改动时是空列表；行数太多、没有比较时为空。"""
    old, new = split_lines(old_text), split_lines(new_text)
    head = _same_from_start(old, new)
    shorter = min(len(old), len(new)) - head
    tail = _same_from_start(islice(reversed(old), shorter), islice(reversed(new), shorter))
    if len(old) + len(new) - 2 * (head + tail) > COMPARE_MAX_LINES:
        return None
    # 两头各留几行当上下文
    skipped, dropped = max(head - CONTEXT_LINES, 0), max(tail - CONTEXT_LINES, 0)
    old_part, new_part = old[skipped : len(old) - dropped], new[skipped : len(new) - dropped]
    groups = SequenceMatcher(None, old_part, new_part).get_grouped_opcodes(CONTEXT_LINES)
    return [
        line
        for opcode in chain.from_iterable(groups)
        for line in _opcode_lines(opcode, old_part, new_part, skipped)
    ]
