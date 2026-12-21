"""送模型时附上的图片上下文（docs/design/knowledge-figures-v1.md 第 5.2 节）。

上下文让描述用上文档里的叫法（如「对标账号」「草稿箱」）。每张图按 sha256 只算一次，
取它在文档里第一次出现的位置：

- heading：前面最近的一个标题；
- caption：紧挨着的图注，先看后一个块、再看前一个块（和 insert.py 插回原文时的规则一致）；
- before、after：前后各 CONTEXT_CHARS 个字的正文（段落、列表项），跳过标题、图注、表格和别的图。

上下文和图里的文字一样是文档内容，只当数据交给模型（见 prompt.py）。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from app.knowledge.ingest.parsing import Block, BlockKind

__all__ = ["CONTEXT_CHARS", "FigureContext", "figure_contexts"]

CONTEXT_CHARS = 200
_BODY_KINDS = frozenset({BlockKind.PARAGRAPH, BlockKind.LIST_ITEM})
_SEPARATOR = "\n"


@dataclass(frozen=True, slots=True)
class FigureContext:
    heading: str = ""
    caption: str = ""
    before: str = ""
    after: str = ""

    @property
    def empty(self) -> bool:
        return not (self.heading or self.caption or self.before or self.after)


def _caption(blocks: Sequence[Block], index: int) -> str:
    for neighbour in (index + 1, index - 1):
        if 0 <= neighbour < len(blocks) and blocks[neighbour].kind is BlockKind.CAPTION:
            return blocks[neighbour].text.strip()[:CONTEXT_CHARS]
    return ""


def _body(blocks: Iterable[Block]) -> Iterator[str]:
    for block in blocks:
        text = block.text.strip()
        if block.kind in _BODY_KINDS and text:
            yield text


def _take(texts: Iterator[str]) -> list[str]:
    """按顺序取，凑够 CONTEXT_CHARS 个字就停；最后一段可能超出，由调用方截断。"""
    taken: list[str] = []
    total = 0
    for text in texts:
        taken.append(text)
        total += len(text)
        if total >= CONTEXT_CHARS:
            break
    return taken


def _before(blocks: Sequence[Block], index: int) -> str:
    """图片之前的正文：从近到远取，再按原文顺序拼起来，留最后 CONTEXT_CHARS 个字。"""
    nearest_first = (blocks[at] for at in range(index - 1, -1, -1))
    texts = _take(_body(nearest_first))
    return _SEPARATOR.join(reversed(texts))[-CONTEXT_CHARS:].strip()


def _after(blocks: Sequence[Block], index: int) -> str:
    following = (blocks[at] for at in range(index + 1, len(blocks)))
    return _SEPARATOR.join(_take(_body(following)))[:CONTEXT_CHARS].strip()


def figure_contexts(blocks: Sequence[Block]) -> dict[str, FigureContext]:
    """键是图片的 sha256；同一张图出现几处都只取第一处。"""
    contexts: dict[str, FigureContext] = {}
    heading = ""
    for index, block in enumerate(blocks):
        if block.kind is BlockKind.HEADING:
            heading = block.text.strip()[:CONTEXT_CHARS]
            continue
        digest = block.figure
        if block.kind is not BlockKind.FIGURE or not digest or digest in contexts:
            continue
        contexts[digest] = FigureContext(
            heading=heading,
            caption=_caption(blocks, index),
            before=_before(blocks, index),
            after=_after(blocks, index),
        )
    return contexts
