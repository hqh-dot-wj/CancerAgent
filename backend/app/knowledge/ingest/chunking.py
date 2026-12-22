"""分段与分块（docs/design/knowledge-v1.md 第 5 节）。纯计算，输入清洗后的块。

- 段落是检索返回的单位：同一标题路径下的连续正文用换行拼接，不超过 paragraph_max_chars；
  表格、代码各自成段，超长的表格按行切开、每段都重复表头。
- 标题路径去冗余，只有序号的标题忽略；没有正文的标题自己成段，路径含它自己。
- 部分页送 OCR 时，OCR 页上认出的标题只管 OCR 页，回到本地解析的页就出栈。
- 紧挨在表格前的图注（表题）和表格同一段；短于 chunk_min_chars 的正文段并进同一节的相邻段，
  表格前后的引导语、注释并进表格段。
- 分块是向量化和关键词匹配的单位：在句末断开，相邻块重叠 overlap_sentences 句。

句子切分、装箱、表格按行切在 packing.py。
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum

from app.knowledge.ingest.packing import pack, split_sentences, split_table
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

# 只有序号的标题：不含汉字和字母、最多两位数字，如「01」「3.」「(2)」；年份这类 4 位数字的不算
_ORDINAL_HEADING = re.compile(r"[\W_]*\d{1,2}[\W_]*")
_SPACES = re.compile(r"\s+")


class ParagraphKind(StrEnum):
    TEXT = "text"
    TABLE = "table"
    CODE = "code"


# 短段可以并进的段落：正文段，以及表格段（表格前的引导语、后面的注释）
_HOST_KINDS = frozenset({ParagraphKind.TEXT, ParagraphKind.TABLE})


@dataclass(frozen=True, slots=True)
class ParagraphDraft:
    title_path: tuple[str, ...]
    content: str
    page_start: int | None = None
    page_end: int | None = None
    kind: ParagraphKind = ParagraphKind.TEXT


@dataclass(slots=True)
class _Heading:
    level: int
    text: str
    page: int | None
    used: bool = False
    ocr: bool = False  # 出自 OCR 页：回到本地解析的页时出栈


def _pages_of(block: Block) -> list[int]:
    return [block.page] if block.page is not None else []


class _ParagraphBuilder:
    """标题路径栈：遇到 n 级标题，弹出所有 ≥ n 级的项再压入。"""

    def __init__(self, policy: ChunkPolicy, ocr_pages: Collection[int] = ()) -> None:
        self._max = policy.paragraph_max_chars
        self._ocr_pages = frozenset(ocr_pages)
        self._stack: list[_Heading] = []
        self._buffer: list[str] = []
        self._size = 0
        self._pages: list[int] = []
        # 还没定去处的图注：后面紧跟表格就是表题，和表格同一段；否则照旧当正文
        self._caption: Block | None = None
        self.paragraphs: list[ParagraphDraft] = []

    def add(self, block: Block) -> None:
        caption, self._caption = self._caption, None
        if caption is not None and block.kind is not BlockKind.TABLE:
            self._body(caption)
            caption = None
        self._leave_ocr_pages(block)
        match block.kind:
            case BlockKind.HEADING:
                self._heading(block)
            case BlockKind.TABLE:
                self._table(block, caption)
            case BlockKind.CODE:
                self._code(block)
            case BlockKind.CAPTION:
                self._caption = block
            case _:
                self._body(block)

    def finish(self) -> list[ParagraphDraft]:
        if self._caption is not None:
            self._body(self._caption)
            self._caption = None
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
        while self._stack and self._stack[-1].level >= level:
            self._pop()

    def _pop(self) -> None:
        """没有正文的标题（如只有标题的幻灯片）自己成一段，文字不丢。

        先成段再出栈：路径里有它自己，不然顶层标题的这一段路径为空，又会被短段合并并进别处。
        """
        heading = self._stack[-1]
        if not heading.used:
            pages = [heading.page] if heading.page is not None else []
            self._emit(heading.text, pages, ParagraphKind.TEXT)
        self._stack.pop()

    def _leave_ocr_pages(self, block: Block) -> None:
        """回到本地解析的页时，OCR 页上的标题出栈。

        本地页只认得出编号标题（PDF 文本层没有标题信息），OCR 页上的标题要是留在栈里，后面本地页
        的内容都会挂到它下面。本地页的标题只在离开 OCR 页之后才入栈，OCR 的标题总在栈顶一段。
        """
        if block.page is None or block.page in self._ocr_pages:
            return
        if not self._stack or not self._stack[-1].ocr:
            return
        self._flush()
        while self._stack and self._stack[-1].ocr:
            self._pop()

    def _heading(self, block: Block) -> None:
        text = block.text.strip()
        if _ORDINAL_HEADING.fullmatch(text):
            return
        self._flush()
        level = max(block.level, 1)
        self._pop_to(level)
        ocr = block.page in self._ocr_pages
        self._stack.append(_Heading(level, text, block.page, ocr=ocr))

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

    def _table(self, block: Block, caption: Block | None = None) -> None:
        """caption 是紧挨在表格前的图注（表题），放在表格前面；超长切开时每段都带上。"""
        self._flush()
        text, pages = block.text.strip(), _pages_of(block)
        if caption is not None:
            text = f"{caption.text.strip()}\n{text}"
            pages += _pages_of(caption)
        for piece in split_table(text, self._max):
            self._emit(piece, pages, ParagraphKind.TABLE)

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
    """host 是同一节或其子节里的正文段、表格段，并进来之后不超长。

    空路径（第一个标题之前的内容，或认不出标题的文档）只和空路径合并：空路径是任何路径的前缀，
    按前缀判断会把它并进不相干的章节。
    """
    path = short.title_path
    if host.kind not in _HOST_KINDS or (host.title_path and not path):
        return False
    return (
        host.title_path[: len(path)] == path
        and len(host.content) + 1 + len(short.content) <= max_chars
    )


def _joined(
    first: ParagraphDraft, second: ParagraphDraft, title_path: tuple[str, ...]
) -> ParagraphDraft:
    """两段接成一段；有一段是表格，合并后仍是表格段（分块时按行切、重复表头）。"""
    bounds = (first.page_start, first.page_end, second.page_start, second.page_end)
    pages = [page for page in bounds if page is not None]
    start, end = (min(pages), max(pages)) if pages else (None, None)
    table = ParagraphKind.TABLE in (first.kind, second.kind)
    kind = ParagraphKind.TABLE if table else ParagraphKind.TEXT
    return ParagraphDraft(title_path, f"{first.content}\n{second.content}", start, end, kind)


def _settle(merged: list[ParagraphDraft], short: ParagraphDraft, max_chars: int) -> None:
    """并不进后一段的短段：能并进前一段就并，否则原样保留。"""
    if merged and _absorbs(merged[-1], short, max_chars):
        merged[-1] = _joined(merged[-1], short, merged[-1].title_path)
    else:
        merged.append(short)


def _after_table(merged: Sequence[ParagraphDraft], short: ParagraphDraft, max_chars: int) -> bool:
    """短段紧跟在表格段后面，而且能并进去：多是表格的注释、数据来源。"""
    return bool(merged) and (
        merged[-1].kind is ParagraphKind.TABLE and _absorbs(merged[-1], short, max_chars)
    )


def merge_short_paragraphs(
    paragraphs: Sequence[ParagraphDraft], *, min_chars: int, max_chars: int
) -> list[ParagraphDraft]:
    """短于 min_chars 的正文段并进相邻段：紧跟在表格后的并进表格，其余先看后一段，再看前一段。

    对方的标题路径要以短段的路径开头（同一节或它的子节），合并后用对方的路径。对方可以是正文段
    或表格段：表格前的引导语、后面的注释和表格同一段，不各自成很短的段。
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
        if not _is_short(current, min_chars):
            merged.append(current)
        elif _after_table(merged, current, max_chars):
            merged[-1] = _joined(merged[-1], current, merged[-1].title_path)
        else:
            carry = current
    if carry is not None:
        _settle(merged, carry, max_chars)
    return merged


def build_paragraphs(
    blocks: Sequence[Block], policy: ChunkPolicy, *, ocr_pages: Collection[int] = ()
) -> list[ParagraphDraft]:
    """按文档顺序输出段落；标题本身不进正文，记在 title_path 里。

    ocr_pages 是送了 OCR 的页（blocks.json 的 ocr_pages），这些页上的标题只管这些页。
    """
    builder = _ParagraphBuilder(policy, ocr_pages)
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
