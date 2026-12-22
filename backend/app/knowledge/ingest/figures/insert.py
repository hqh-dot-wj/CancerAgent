"""把 FIGURE 块换成图片描述（docs/design/knowledge-figures-v1.md 第 6 节）。

chunk 阶段在清洗原文之后调用（version_rows.prepare_blocks）：页眉页脚、水印只在原文里找，
描述插在页末也不会挡住页脚。换完之后块序列里不再有 FIGURE 块，描述只做逐块规整，再当普通段落
参与分段和分块，标题路径、短段合并都照旧。

- 有描述（described，且不是装饰图）的图换成「[图] 标题」一段，后面跟描述正文；图表用「[图表]」；
- 紧挨着的图注（CAPTION，先看后一个、再看前一个）并进标题行的括号里，不再单独成段：
  「[图表] 股价走势对比（数据来源：聚源）」；图注已经包含标题（或反过来）时只留长的那个；
- 标题行单独成块，正文除表格外每行一块：清洗只在块内合并断行，模型输出里的换行都是有意的，
  分开成块就不会被当成断行接起来（标题和正文第一句粘成一行）；
- 描述里的 Markdown 表格单独成 TABLE 块，分块时不从中间切开；正文以表格开头时，标题行记成
  CAPTION，分段时和表格同一段（chunking 的表题规则），不留在上一段正文的末尾；
- 没有描述的 FIGURE 块直接丢掉，和图片理解上线之前的结果一致。
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace

from app.knowledge.ingest.figures.state import DescriptionKind, FigureItem, FigureStatus
from app.knowledge.ingest.parsing import Block, BlockKind

__all__ = ["CHART_LABEL", "FIGURE_LABEL", "describe_blocks", "describable"]

FIGURE_LABEL = "[图]"
CHART_LABEL = "[图表]"
_LABELS = frozenset({FIGURE_LABEL, CHART_LABEL})
_TABLE_LINE_PREFIX = "|"


def describable(item: FigureItem | None) -> bool:
    """这张图有能进正文的描述。"""
    if item is None or item.status is not FigureStatus.DESCRIBED:
        return False
    if item.kind is DescriptionKind.DECORATIVE:
        return False
    return bool(item.title.strip() or item.content.strip())


def _caption_at(blocks: Sequence[Block], index: int) -> int | None:
    """FIGURE 块旁边的图注下标：先看后一个，再看前一个。"""
    for neighbour in (index + 1, index - 1):
        if 0 <= neighbour < len(blocks) and blocks[neighbour].kind is BlockKind.CAPTION:
            return neighbour
    return None


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def _head(item: FigureItem, caption: str) -> str:
    """标题行：「[图] 标题（图注）」；两者有一个包含另一个时只留长的。

    图注已经清洗过（NFKC），模型给的标题还没有：比较前统一成 NFKC，全角标点不挡住包含关系。
    """
    label = CHART_LABEL if item.kind is DescriptionKind.CHART else FIGURE_LABEL
    title = item.title.strip()
    if not caption or _nfkc(caption) in _nfkc(title):
        return f"{label} {title}".rstrip()
    if not title or _nfkc(title) in _nfkc(caption):
        return f"{label} {caption}"
    return f"{label} {title}（{caption}）"


def _segments(content: str) -> Iterator[tuple[bool, list[str]]]:
    """按「是不是表格行」把正文切成连续的段：(是表格, 行)。"""
    current: list[str] = []
    in_table = False
    for line in content.strip().splitlines():
        is_table = line.lstrip().startswith(_TABLE_LINE_PREFIX)
        if current and is_table != in_table:
            yield in_table, current
            current = []
        in_table = is_table
        current.append(line)
    if current:
        yield in_table, current


def _content_blocks(content: str, page: int | None) -> list[Block]:
    """描述正文：连续的表格行合成一个 TABLE 块，其余每个非空行一个段落。"""
    blocks: list[Block] = []
    for is_table, lines in _segments(content):
        if is_table:
            blocks.append(Block(BlockKind.TABLE, "\n".join(lines), page=page))
            continue
        texts = (line.strip() for line in lines)
        blocks.extend(Block(BlockKind.PARAGRAPH, text, page=page) for text in texts if text)
    return blocks


def _description_blocks(item: FigureItem, caption: str, page: int | None) -> list[Block]:
    head = _head(item, caption)
    body = _content_blocks(item.content, page)
    if head in _LABELS and body and body[0].kind is BlockKind.PARAGRAPH:
        # 没有标题也没有图注：标签接在第一行正文前，不单独留一个「[图]」
        return [replace(body[0], text=f"{head} {body[0].text}"), *body[1:]]
    starts_with_table = bool(body) and body[0].kind is BlockKind.TABLE
    kind = BlockKind.CAPTION if starts_with_table else BlockKind.PARAGRAPH
    return [Block(kind, head, page=page), *body]


def describe_blocks(blocks: Sequence[Block], items: Mapping[str, FigureItem]) -> tuple[Block, ...]:
    """items 是 figures.json 的条目（键 sha256）；没有 FIGURE 块时原样返回。"""
    if not any(block.kind is BlockKind.FIGURE for block in blocks):
        return tuple(blocks)
    merged: set[int] = set()
    replacements: dict[int, list[Block]] = {}
    for index, block in enumerate(blocks):
        if block.kind is not BlockKind.FIGURE:
            continue
        item = items.get(block.figure or "")
        if not describable(item) or item is None:
            replacements[index] = []
            continue
        at = _caption_at(blocks, index)
        caption = blocks[at].text.strip() if at is not None and at not in merged else ""
        if caption and at is not None:
            merged.add(at)
        replacements[index] = _description_blocks(item, caption, block.page)
    result: list[Block] = []
    for index, block in enumerate(blocks):
        if index in merged:
            continue
        result.extend(replacements.get(index, [block]))
    return tuple(result)
