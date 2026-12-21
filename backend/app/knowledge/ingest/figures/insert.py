"""把 FIGURE 块换成图片描述（docs/design/knowledge-figures-v1.md 第 6 节）。

chunk 阶段在清洗之前调用：换完之后块序列里不再有 FIGURE 块，描述当普通段落参与清洗、
分段和分块，标题路径、短段合并都照旧。

- 有描述（described，且不是装饰图）的图换成「[图] 标题」开头的段落；图表用「[图表]」；
- 紧挨着的图注（CAPTION，先看后一个、再看前一个）并进来作为第一行，不再单独成段；
- 描述里的 Markdown 表格单独成 TABLE 块，分块时不从中间切开；
- 没有描述的 FIGURE 块直接丢掉，和图片理解上线之前的结果一致。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence

from app.knowledge.ingest.figures.state import DescriptionKind, FigureItem, FigureStatus
from app.knowledge.ingest.parsing import Block, BlockKind

__all__ = ["CHART_LABEL", "FIGURE_LABEL", "describe_blocks", "describable"]

FIGURE_LABEL = "[图]"
CHART_LABEL = "[图表]"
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


def _head_lines(item: FigureItem, caption: str) -> list[str]:
    label = CHART_LABEL if item.kind is DescriptionKind.CHART else FIGURE_LABEL
    title = item.title.strip()
    if not caption:
        return [f"{label} {title}".rstrip()]
    lines = [f"{label} {caption}"]
    if title and title != caption:
        lines.append(title)
    return lines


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


def _description_blocks(item: FigureItem, caption: str, page: int | None) -> list[Block]:
    blocks: list[Block] = []
    pending = _head_lines(item, caption)
    for is_table, lines in _segments(item.content):
        if is_table:
            blocks.append(Block(BlockKind.PARAGRAPH, "\n".join(pending).strip(), page=page))
            blocks.append(Block(BlockKind.TABLE, "\n".join(lines), page=page))
            pending = []
            continue
        pending.extend(lines)
    if pending:
        blocks.append(Block(BlockKind.PARAGRAPH, "\n".join(pending).strip(), page=page))
    return [block for block in blocks if block.text]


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
