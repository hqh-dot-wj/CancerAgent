"""清洗（docs/design/knowledge-v1.md 第 5 节）：统一字符、去控制字符、合并断行、去页眉页脚和水印。

纯计算：输入解析出的块，输出清洗后的块，分块前调用一次。
表格和代码保留换行：表格要按行切，代码的缩进有意义，代码也不做 NFKC。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from app.knowledge.ingest.parsing.ir import Block, BlockKind
from app.knowledge.text.normalize import fold

__all__ = ["clean", "join_lines"]

EDGE_LINES = 2  # 页眉页脚只看每页前两行和后两行
MIN_PAGES_FOR_EDGES = 4  # 页数不少于 4 才判断页眉页脚
MIN_WATERMARK_PAGES = 3  # 单独成行的网址在这么多个不同的页上出现，当水印删掉

# 统一成 \n 的换行写法；其余控制字符（C0、C1）和常见的不可见格式字符直接去掉，保留 \t 和 \n
_LINE_BREAKS = re.compile(r"\r\n?|[\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
_INVISIBLE = re.compile(
    "[\x00-\x08\x0e-\x1b\x1f\x7f-\x84\x86-\x9f\u00ad\u061c\u180e"
    "\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb]"
)
_INLINE_SPACE = re.compile(r"[^\S\n]+")
_DIGITS = re.compile(r"\d+")
# 水印只认带协议或 www. 的网址：Node.js、3.14 这类带点的词不算
_URL_LINE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003134f]")
_SENTENCE_END_CHARS = frozenset("。！？；.!?;")
_CLOSERS = "”’」』）)]】》\"'"

_VERBATIM_KINDS = frozenset({BlockKind.TABLE, BlockKind.CODE})
_SINGLE_LINE_KINDS = frozenset({BlockKind.HEADING, BlockKind.FORMULA})
# 只在正文类的块里找页眉页脚：表格每页重复的表头不能删
_EDGE_KINDS = frozenset(
    {BlockKind.PARAGRAPH, BlockKind.HEADING, BlockKind.LIST_ITEM, BlockKind.CAPTION}
)


@dataclass(slots=True)
class _Item:
    block: Block
    lines: list[str]


def _is_han(ch: str) -> bool:
    return bool(_HAN.match(ch))


def _normalize_lines(block: Block) -> list[str]:
    """逐行规范：正文 NFKC、行内连续空白合成一个；代码只去不可见字符和行尾空白。"""
    text = block.text if block.kind is BlockKind.CODE else unicodedata.normalize("NFKC", block.text)
    text = _INVISIBLE.sub("", _LINE_BREAKS.sub("\n", text))
    if block.kind is BlockKind.CODE:
        lines = [line.rstrip() for line in text.split("\n")]
        while lines and not lines[-1]:
            lines.pop()
        first = next((index for index, line in enumerate(lines) if line), len(lines))
        return lines[first:]
    stripped = (_INLINE_SPACE.sub(" ", line).strip() for line in text.split("\n"))
    return [line for line in stripped if line]


def _joiner(left: str, right: str) -> str:
    """汉字前不加空格（左边是英文字母或数字时除外）；其余情况补一个空格。"""
    if _is_han(right) and not (left.isascii() and left.isalnum()):
        return ""
    return " "


def _continues(previous: str, following: str) -> bool:
    """断行：上一行不以句末标点结尾，下一行以汉字或小写字母开头。"""
    tail = previous.rstrip(_CLOSERS) or previous
    head = following[0]
    return tail[-1] not in _SENTENCE_END_CHARS and (_is_han(head) or head.islower())


def join_lines(lines: Sequence[str], *, force: bool = False) -> str:
    """合并断行；force 为真时所有行都接起来（标题、公式只有一行）。"""
    if not lines:
        return ""
    parts = [lines[0]]
    previous = lines[0]
    for line in lines[1:]:
        if force or _continues(previous, line):
            parts.append(_joiner(previous[-1], line[0]))
        else:
            parts.append("\n")
        parts.append(line)
        previous = line
    return "".join(parts)


def _assemble(item: _Item) -> Block | None:
    kind = item.block.kind
    if kind in _VERBATIM_KINDS:
        text = "\n".join(item.lines)
    else:
        text = join_lines(item.lines, force=kind in _SINGLE_LINE_KINDS)
    if not text.strip():
        return None
    return replace(item.block, text=text)


def _edge_key(line: str) -> str:
    """页码每页不同：数字统一成 #，「第 3 页」和「第 4 页」算同一段文字。"""
    return _DIGITS.sub("#", fold(line))


def _page_positions(items: Sequence[_Item]) -> dict[int, list[tuple[int, int]]]:
    """每页正文类行的位置 (块序号, 行序号)，按文档顺序。"""
    positions: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for index, item in enumerate(items):
        page = item.block.page
        if page is not None and item.block.kind in _EDGE_KINDS:
            positions[page].extend((index, line) for line in range(len(item.lines)))
    return positions


def _edges(positions: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    head = list(positions[:EDGE_LINES])
    tail = [position for position in positions[-EDGE_LINES:] if position not in head]
    return head + tail


def _repeated_keys(edges: dict[int, list[tuple[str, tuple[int, int]]]], pages: int) -> set[str]:
    """同一页里重复的文字只算一次。"""
    per_page = [{key for key, _ in page_edges} for page_edges in edges.values()]
    counts = Counter(key for keys in per_page for key in keys)
    return {key for key, seen in counts.items() if key and seen * 2 >= pages}


def _drop_page_edges(items: list[_Item]) -> None:
    """一页前两行或后两行里的文字，在至少一半的页上重复出现，就当页眉页脚删掉。"""
    pages = {item.block.page for item in items if item.block.page is not None}
    if len(pages) < MIN_PAGES_FOR_EDGES:
        return
    edges = {
        page: [(_edge_key(items[i].lines[j]), (i, j)) for i, j in _edges(positions)]
        for page, positions in _page_positions(items).items()
    }
    repeated = _repeated_keys(edges, len(pages))
    if not repeated:
        return
    doomed = _doomed_positions(edges.values(), repeated)
    for index, item in enumerate(items):
        item.lines = [line for j, line in enumerate(item.lines) if (index, j) not in doomed]


def _doomed_positions(
    edges: Iterable[list[tuple[str, tuple[int, int]]]], repeated: set[str]
) -> set[tuple[int, int]]:
    return {position for page in edges for key, position in page if key in repeated}


def _text_items(items: Sequence[_Item]) -> list[_Item]:
    """有页码的正文类块：表格、代码不参与页眉页脚和水印判断。"""
    return [
        item for item in items if item.block.page is not None and item.block.kind in _EDGE_KINDS
    ]


def _drop_watermarks(items: list[_Item]) -> None:
    """单独成行的网址在至少 MIN_WATERMARK_PAGES 个不同的页上出现，不管位置都当水印删掉。

    OCR 只在部分页上认得出水印，达不到页眉页脚「一半的页」的门槛。
    """
    pages: defaultdict[str, set[int | None]] = defaultdict(set)
    candidates = _text_items(items)
    for item in candidates:
        for line in item.lines:
            if _URL_LINE.fullmatch(line):
                pages[fold(line)].add(item.block.page)
    marks = {key for key, seen in pages.items() if len(seen) >= MIN_WATERMARK_PAGES}
    if not marks:
        return
    for item in candidates:
        item.lines = [line for line in item.lines if fold(line) not in marks]


def clean(blocks: Sequence[Block]) -> tuple[Block, ...]:
    """清洗后为空的块会被丢掉；块的类型、层级、页码不变。"""
    items = [_Item(block, _normalize_lines(block)) for block in blocks]
    _drop_page_edges(items)
    _drop_watermarks(items)
    assembled = (_assemble(item) for item in items)
    return tuple(block for block in assembled if block is not None)
