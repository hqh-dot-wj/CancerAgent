"""分段与分块（docs/design/knowledge-v1.md 第 5 节）。纯计算，输入清洗后的块。

- 段落是检索返回的单位：同一标题路径下的连续正文用换行拼接，不超过 paragraph_max_chars；
  表格、代码各自成段，超长的表格按行切开、每段都重复表头。
- 标题路径去冗余，只有序号的标题忽略；短于 chunk_min_chars 的正文段并进同一节的相邻段。
- 分块是向量化和关键词匹配的单位：在句末断开，相邻块重叠 overlap_sentences 句。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from app.knowledge.ingest.parsing.ir import Block, BlockKind
from app.knowledge.schemas.common import ChunkPolicy
from app.knowledge.text.normalize import fold

__all__ = [
    "ParagraphDraft",
    "ParagraphKind",
    "build_chunks",
    "build_paragraphs",
    "compact_titles",
    "merge_short_paragraphs",
    "pack",
    "split_sentences",
    "split_table",
]

# 句末：中文的 。！？； 直接断开；英文的 .!?; 后面要跟空白、文末或非 ASCII 字符（NFKC 之后
# 中文的全角 ！？； 已经变成半角，紧跟汉字），这样 3.14、example.com 不会被切开；换行一律断开。
# 句末标点后面的右引号、右括号跟着前一句走。
_CLOSERS = "”’」』）)\\]】》\"'"
_SENTENCE_END = re.compile(
    rf"(?:[。！？；]+[{_CLOSERS}]*|[.!?;]+[{_CLOSERS}]*(?=\s|$|[^\x00-\x7f]))\s*|\n\s*"
)
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
# 只有序号的标题：不含汉字和字母、最多两位数字，如「01」「3.」「(2)」；年份这类 4 位数字的不算
_ORDINAL_HEADING = re.compile(r"[\W_]*\d{1,2}[\W_]*")
_SPACES = re.compile(r"\s+")


class ParagraphKind(StrEnum):
    TEXT = "text"
    TABLE = "table"
    CODE = "code"


@dataclass(frozen=True, slots=True)
class ParagraphDraft:
    title_path: tuple[str, ...]
    content: str
    page_start: int | None = None
    page_end: int | None = None
    kind: ParagraphKind = ParagraphKind.TEXT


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


def _header_rows(lines: Sequence[str]) -> int:
    """Markdown 表格的表头是第一行加分隔行；没有分隔行时只算第一行。"""
    has_separator = len(lines) > 1 and _TABLE_SEPARATOR.match(lines[1]) is not None
    return 2 if has_separator else 1


def split_table(text: str, max_chars: int, *, overlap: int = 0, min_chars: int = 0) -> list[str]:
    """表格按行切，每段都重复表头。表头占了一半以上的篇幅时只按行切，不再重复表头。"""
    if len(text) <= max_chars:
        return [text]
    lines = text.split("\n")
    header_rows = _header_rows(lines)
    header = "\n".join(lines[:header_rows])
    rows = [line + "\n" for line in lines[header_rows:]]
    budget = max_chars - len(header) - 1
    if not rows or budget * 2 < max_chars:
        all_rows = [line + "\n" for line in lines]
        packed = pack(all_rows, max_chars=max_chars, min_chars=min_chars, overlap=overlap)
        return [piece.strip("\n") for piece in packed if piece.strip()]
    packed = pack(rows, max_chars=budget, min_chars=min_chars, overlap=overlap)
    return [header + "\n" + piece.strip("\n") for piece in packed if piece.strip()]


@dataclass(slots=True)
class _Heading:
    level: int
    text: str
    page: int | None
    used: bool = False


def _pages_of(block: Block) -> list[int]:
    return [block.page] if block.page is not None else []


class _ParagraphBuilder:
    """标题路径栈：遇到 n 级标题，弹出所有 ≥ n 级的项再压入。"""

    def __init__(self, policy: ChunkPolicy) -> None:
        self._max = policy.paragraph_max_chars
        self._stack: list[_Heading] = []
        self._buffer: list[str] = []
        self._size = 0
        self._pages: list[int] = []
        self.paragraphs: list[ParagraphDraft] = []

    def add(self, block: Block) -> None:
        match block.kind:
            case BlockKind.HEADING:
                self._heading(block)
            case BlockKind.TABLE:
                self._table(block)
            case BlockKind.CODE:
                self._code(block)
            case _:
                self._body(block)

    def finish(self) -> list[ParagraphDraft]:
        self._flush()
        self._pop_to(0)
        return self.paragraphs

    def _emit(self, content: str, pages: Sequence[int], kind: ParagraphKind) -> None:
        text = content.strip("\n") if kind is ParagraphKind.CODE else content.strip()
        if not text:
            return
        for heading in self._stack:
            heading.used = True
        path = compact_titles([heading.text for heading in self._stack])
        start, end = (min(pages), max(pages)) if pages else (None, None)
        self.paragraphs.append(ParagraphDraft(path, text, start, end, kind))

    def _flush(self) -> None:
        if self._buffer:
            self._emit("\n".join(self._buffer), self._pages, ParagraphKind.TEXT)
        self._buffer, self._size, self._pages = [], 0, []

    def _pop_to(self, level: int) -> None:
        """没有正文的标题（如只有标题的幻灯片）自己成一段，文字不丢。"""
        while self._stack and self._stack[-1].level >= level:
            heading = self._stack.pop()
            if not heading.used:
                pages = [heading.page] if heading.page is not None else []
                self._emit(heading.text, pages, ParagraphKind.TEXT)

    def _heading(self, block: Block) -> None:
        text = block.text.strip()
        if _ORDINAL_HEADING.fullmatch(text):
            return
        self._flush()
        level = max(block.level, 1)
        self._pop_to(level)
        self._stack.append(_Heading(level, text, block.page))

    def _body(self, block: Block) -> None:
        text = block.text.strip()
        if not text:
            return
        if self._buffer and self._size + 1 + len(text) > self._max:
            self._flush()
        if len(text) > self._max:
            pieces = pack(split_sentences(text), max_chars=self._max)
            for piece in pieces[:-1]:
                self._emit(piece, _pages_of(block), ParagraphKind.TEXT)
            text = pieces[-1].strip()
        self._size += len(text) + (1 if self._buffer else 0)
        self._buffer.append(text)
        self._pages.extend(_pages_of(block))

    def _table(self, block: Block) -> None:
        self._flush()
        for piece in split_table(block.text.strip(), self._max):
            self._emit(piece, _pages_of(block), ParagraphKind.TABLE)

    def _code(self, block: Block) -> None:
        self._flush()
        for piece in pack(block.text.splitlines(keepends=True), max_chars=self._max):
            self._emit(piece, _pages_of(block), ParagraphKind.CODE)


def _title_key(title: str) -> str:
    return _SPACES.sub("", fold(title))


def _covers(longer: str, shorter: str) -> bool:
    """shorter 是 longer 里的一段，且不短于它的一半：同一句话的重复，不是子节名。

    「软镜」之于「内窥镜：6月软镜5亿元，硬镜5.5亿元」是子节名，不算重复。
    """
    return shorter in longer and len(shorter) * 2 >= len(longer)


def compact_titles(titles: Sequence[str]) -> tuple[str, ...]:
    """标题路径去冗余：一个标题重复了另一个（见 _covers）时只留长的，完全相同的只留第一次出现的。

    OCR 常把同一句话认成相邻两级标题，或在下层重复上层的标题。
    """
    kept: list[tuple[str, str]] = []
    for title in titles:
        key = _title_key(title)
        if not key or any(_covers(other, key) for other, _ in kept):
            continue
        kept = [(other, text) for other, text in kept if not _covers(key, other)]
        kept.append((key, title))
    return tuple(text for _, text in kept)


def _is_short(paragraph: ParagraphDraft, min_chars: int) -> bool:
    return paragraph.kind is ParagraphKind.TEXT and len(paragraph.content) < min_chars


def _absorbs(host: ParagraphDraft, short: ParagraphDraft, max_chars: int) -> bool:
    """host 是同一节或其子节里的正文段，并进来之后不超长。"""
    return (
        host.kind is ParagraphKind.TEXT
        and host.title_path[: len(short.title_path)] == short.title_path
        and len(host.content) + 1 + len(short.content) <= max_chars
    )


def _joined(
    first: ParagraphDraft, second: ParagraphDraft, title_path: tuple[str, ...]
) -> ParagraphDraft:
    bounds = (first.page_start, first.page_end, second.page_start, second.page_end)
    pages = [page for page in bounds if page is not None]
    start, end = (min(pages), max(pages)) if pages else (None, None)
    return ParagraphDraft(title_path, f"{first.content}\n{second.content}", start, end)


def _settle(merged: list[ParagraphDraft], short: ParagraphDraft, max_chars: int) -> None:
    """并不进后一段的短段：能并进前一段就并，否则原样保留。"""
    if merged and _absorbs(merged[-1], short, max_chars):
        merged[-1] = _joined(merged[-1], short, merged[-1].title_path)
    else:
        merged.append(short)


def merge_short_paragraphs(
    paragraphs: Sequence[ParagraphDraft], *, min_chars: int, max_chars: int
) -> list[ParagraphDraft]:
    """短于 min_chars 的正文段并进相邻正文段：先看后一段，再看前一段。

    对方的标题路径要以短段的路径开头（同一节或它的子节），合并后用对方的路径。
    不同小节之间不合并：幻灯片里只有图表标题的页各自保留。
    """
    merged: list[ParagraphDraft] = []
    carry: ParagraphDraft | None = None
    for paragraph in paragraphs:
        current = paragraph
        if carry is not None:
            if _absorbs(current, carry, max_chars):
                current = _joined(carry, current, current.title_path)
            else:
                _settle(merged, carry, max_chars)
            carry = None
        if _is_short(current, min_chars):
            carry = current
        else:
            merged.append(current)
    if carry is not None:
        _settle(merged, carry, max_chars)
    return merged


def build_paragraphs(blocks: Sequence[Block], policy: ChunkPolicy) -> list[ParagraphDraft]:
    """按文档顺序输出段落；标题本身不进正文，记在 title_path 里。"""
    builder = _ParagraphBuilder(policy)
    for block in blocks:
        builder.add(block)
    return merge_short_paragraphs(
        builder.finish(),
        min_chars=policy.chunk_min_chars,
        max_chars=policy.paragraph_max_chars,
    )


def build_chunks(paragraph: ParagraphDraft, policy: ChunkPolicy) -> list[str]:
    """块长在 chunk_min_chars 到 chunk_max_chars 之间（下限尽量满足），单句超长时硬切。"""
    limit = policy.chunk_max_chars
    if len(paragraph.content) <= limit:
        return [paragraph.content]
    options = {"min_chars": policy.chunk_min_chars, "overlap": policy.overlap_sentences}
    if paragraph.kind is ParagraphKind.TABLE:
        return split_table(paragraph.content, limit, **options)
    if paragraph.kind is ParagraphKind.CODE:
        lines = paragraph.content.splitlines(keepends=True)
        return [piece.strip("\n") for piece in pack(lines, max_chars=limit, **options)]
    packed = pack(split_sentences(paragraph.content), max_chars=limit, **options)
    return [chunk for chunk in (piece.strip() for piece in packed) if chunk]
