"""幻灯片式 PDF 的页标题（docs/design/knowledge-figures-v1.md 第 8.4 节）。纯函数。

PDF 的文本层没有标题信息，插件只认得出编号标题（numbered_headings.py）。PPT 导出的 PDF、横版
研报的页标题大多不带编号：整份文档一个标题也认不出，正文按段落最大字数硬打包，几页内容混成一段，
页标题又和下一行接成一句（「AI 眼镜的潜在价值技术融合：…」）。幻灯片一页讲一件事、标题在最上面，
所以整份是幻灯片时，每页取一行作这一页的 1 级标题，分段就按页断开。

认作幻灯片要同时满足：
- 有文字层的页不少于 MIN_SLIDE_PAGES 页，其中横版页（宽不小于高的 LANDSCAPE_RATIO 倍）占
  SLIDE_PAGE_SHARE 以上；
- 有文字层的页，每页字数（不计空白）的中位数不超过 SLIDE_MAX_CHARS：横放的报表、文字稿不算。

页标题取每页前 TITLE_SCAN_LINES 行里的第一行，跳过：
- 母版上的页眉页脚：至少 REPEATED_MIN_PAGES 页的文档里，一半以上的页的前几行都有的文字（数字不计，
  页码、日期每页不同也算同一行），清洗时本来也要当页眉页脚删掉；
- 没有汉字和字母的行：页码、日期、「01」这类序号。
跳过的行留在标题前面、顺序不变，清洗照常按每页的前两行判断页眉页脚。跳过之后的第一行太长（超过
HEADING_MAX_CHARS 个字）、像一句话（有逗号、句号、分号，或以冒号结尾）时，这一页不认标题，
文字接在上一页的标题下面。问号、感叹号不算：「下一个增长点在哪里？」这样的页标题很常见。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from app.knowledge.ingest.parsing.numbered_headings import HEADING_MAX_CHARS
from app.knowledge.text.normalize import fold

__all__ = [
    "LANDSCAPE_RATIO",
    "SLIDE_MAX_CHARS",
    "PageText",
    "is_ordinal_heading",
    "is_slide_deck",
    "repeated_lines",
    "split_title",
]

MIN_SLIDE_PAGES = 2
LANDSCAPE_RATIO = 1.2  # 16:9 是 1.78，4:3 是 1.33；A4 横放是 1.41，靠每页字数和文字稿区分
SLIDE_PAGE_SHARE = 0.8
SLIDE_MAX_CHARS = 800
TITLE_SCAN_LINES = 3
REPEATED_MIN_PAGES = 4

_DIGITS = re.compile(r"\d+")
_SPACES = re.compile(r"\s+")
_SENTENCE_MARKS = re.compile(r"[，,。；;]")
_LEAD_IN_END = ("：", ":")
_WORD_CHAR = re.compile(r"[^\W\d_]")  # 汉字或字母
# 只有序号的标题：不含汉字和字母、最多两位数字，如「01」「3.」「(2)」；年份这类 4 位数字的不算
_ORDINAL = re.compile(r"[\W_]*\d{1,2}[\W_]*")


@dataclass(frozen=True, slots=True)
class PageText:
    """有文字层的一页：页码从 1 开始，text 是这一页的文本层（换行原样保留）。"""

    number: int
    text: str
    landscape: bool


def _lines(text: str) -> list[str]:
    stripped = (line.strip() for line in text.split("\n"))
    return [line for line in stripped if line]


def is_ordinal_heading(text: str) -> bool:
    """只有序号的标题（章节扉页上的「01」）：分段时不进标题路径，合并 OCR 时不算页上的标题。"""
    return _ORDINAL.fullmatch(text.strip()) is not None


def is_slide_deck(pages: Sequence[PageText]) -> bool:
    """整份是幻灯片：有文字层的页大多是横版，每页字少。"""
    if len(pages) < MIN_SLIDE_PAGES:
        return False
    landscape = sum(1 for page in pages if page.landscape)
    if landscape < len(pages) * SLIDE_PAGE_SHARE:
        return False
    sizes = sorted(len(_SPACES.sub("", page.text)) for page in pages)
    return sizes[len(sizes) // 2] <= SLIDE_MAX_CHARS


def _line_key(line: str) -> str:
    """和清洗判断页眉页脚的写法一致：页码、日期每页不同，数字统一成 #。"""
    return _DIGITS.sub("#", fold(line))


def _head_keys(page: PageText) -> set[str]:
    return {_line_key(line) for line in _lines(page.text)[:TITLE_SCAN_LINES]}


def repeated_lines(pages: Sequence[PageText]) -> frozenset[str]:
    """母版上的页眉页脚：一半以上的页的前 TITLE_SCAN_LINES 行里都有的文字（按 _line_key 比）。"""
    if len(pages) < REPEATED_MIN_PAGES:
        return frozenset()
    counts = Counter(key for page in pages for key in _head_keys(page))
    return frozenset(key for key, seen in counts.items() if seen * 2 >= len(pages))


def _is_title(line: str) -> bool:
    if len(line) > HEADING_MAX_CHARS or _SENTENCE_MARKS.search(line):
        return False
    return not line.endswith(_LEAD_IN_END)


def split_title(text: str, repeated: Collection[str]) -> tuple[str, str, str] | None:
    """一页文字拆成（标题前的行，页标题，标题后的行），各行原样；认不出标题时是 None。

    repeated 是 repeated_lines 给出的页眉页脚。
    """
    lines = text.split("\n")
    scanned = 0
    for index, raw in enumerate(lines):
        line = raw.strip()
        if not line:
            continue
        scanned += 1
        if scanned > TITLE_SCAN_LINES:
            return None
        if _line_key(line) in repeated or not _WORD_CHAR.search(line):
            continue
        if not _is_title(line):
            return None
        return "\n".join(lines[:index]), line, "\n".join(lines[index + 1 :])
    return None
