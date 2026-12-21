"""Markdown 插件：按 markdown-it-py 的 token 流出标题、段落、列表项、代码块、表格。

这里也放各插件共用的 markdown_table：块结构里的表格一律是 Markdown 表格文本。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence

from bs4 import BeautifulSoup
from markdown_it import MarkdownIt
from markdown_it.token import Token

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.ir import Block, BlockKind, ParsedDocument
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits, TextBudget
from app.knowledge.ingest.parsing.plugins.text import TextPlugin, decode_text

__all__ = ["MarkdownPlugin", "markdown_table"]

logger = logging.getLogger(__name__)

_PARSER = MarkdownIt("commonmark", {"html": True}).enable("table")
_TEXT = TextPlugin()
# 开头的 YAML 元数据不是正文；不去掉的话会被当成 setext 标题，污染后面所有段落的标题路径
_FRONT_MATTER = re.compile(r"\A---[ \t]*\n.*?\n(?:---|\.\.\.)[ \t]*(?:\n|\Z)", re.DOTALL)
_INLINE_TEXT = frozenset({"text", "code_inline", "image"})  # image 的 content 是替代文字
_LINE_BREAKS = frozenset({"softbreak", "hardbreak"})  # 换行留给清洗阶段按中英文规则合并
_HTML_NOISE = ["script", "style", "noscript", "template"]


def markdown_table(rows: Sequence[Sequence[str]]) -> str:
    """第一行作表头；单元格里的空白压成一个空格、竖线转义；行宽不齐时补空单元格。"""
    width = max((len(row) for row in rows), default=0)
    if not width:
        return ""
    lines = [_table_line(row, width) for row in rows]
    lines.insert(1, "|" + " --- |" * width)
    return "\n".join(lines)


def _table_line(row: Sequence[str], width: int) -> str:
    cells = [" ".join(cell.split()).replace("|", "\\|") for cell in row]
    cells.extend([""] * (width - len(cells)))
    return "| " + " | ".join(cells) + " |"


class MarkdownPlugin:
    name = "markdown"
    extensions = frozenset({".md", ".markdown"})

    def matches(self, head: bytes) -> bool:
        """Markdown 和纯文本一样没有魔数，判断规则也一样。"""
        return _TEXT.matches(head)

    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument:
        _ = filename
        try:
            return _parse(data, limits)
        except ParseError:
            raise
        except Exception as exc:
            logger.warning("Markdown 解析失败", exc_info=True)
            raise ParseError(DocumentErrorCode.PARSE_FAILED, "无法解析这个 Markdown 文件") from exc


def _parse(data: bytes, limits: ParseLimits) -> ParsedDocument:
    # 整份源文先过字数上限：表格渲染后会略长，但不会比源文多出数量级
    text = TextBudget(limits).take(decode_text(data)).replace("\r\n", "\n").replace("\r", "\n")
    walker = _Walker()
    for token in _PARSER.parse(_FRONT_MATTER.sub("", text, count=1)):
        walker.feed(token)
    return ParsedDocument(blocks=tuple(walker.blocks), page_count=None)


class _Walker:
    """按 token 顺序出块：inline token 归谁，由它前面的 heading_open、th/td、列表层数决定。"""

    def __init__(self) -> None:
        self.blocks: list[Block] = []
        self._list_depth = 0
        self._heading = 0
        self._rows: list[list[str]] | None = None
        self._handlers: dict[str, Callable[[Token], None]] = {
            "heading_open": self._open_heading,
            "list_item_open": self._enter_item,
            "list_item_close": self._leave_item,
            "inline": self._inline,
            "fence": self._code,
            "code_block": self._code,
            "table_open": self._open_table,
            "tr_open": self._open_row,
            "table_close": self._close_table,
            "html_block": self._html,
        }

    def feed(self, token: Token) -> None:
        handler = self._handlers.get(token.type)
        if handler is not None:
            handler(token)

    def _add(self, kind: BlockKind, text: str, level: int = 0) -> None:
        if text:
            self.blocks.append(Block(kind, text, level=level))

    def _open_heading(self, token: Token) -> None:
        self._heading = int(token.tag[1:])  # tag 是 h1–h6

    def _enter_item(self, token: Token) -> None:
        self._list_depth += 1

    def _leave_item(self, token: Token) -> None:
        self._list_depth -= 1

    def _inline(self, token: Token) -> None:
        text = _inline_text(token)
        level, self._heading = self._heading, 0
        if self._rows is not None:
            if self._rows:
                self._rows[-1].append(text)
        elif level:
            self._add(BlockKind.HEADING, " ".join(text.split()), level)
        else:
            self._add(BlockKind.LIST_ITEM if self._list_depth else BlockKind.PARAGRAPH, text)

    def _code(self, token: Token) -> None:
        self._add(BlockKind.CODE, token.content.strip("\n"))

    def _open_table(self, token: Token) -> None:
        self._rows = []

    def _open_row(self, token: Token) -> None:
        if self._rows is not None:
            self._rows.append([])

    def _close_table(self, token: Token) -> None:
        rows, self._rows = self._rows or [], None
        if any(any(row) for row in rows):
            self._add(BlockKind.TABLE, markdown_table(rows))

    def _html(self, token: Token) -> None:
        soup = BeautifulSoup(token.content, "html.parser")
        for tag in soup.find_all(_HTML_NOISE):
            if not tag.decomposed:
                tag.decompose()
        self._add(BlockKind.PARAGRAPH, " ".join(soup.get_text(" ").split()))


def _inline_text(token: Token) -> str:
    """只留文字：强调、链接这些标记去掉，行内 HTML 标签去掉、标签里的文字留下。"""
    parts: list[str] = []
    for child in token.children or ():
        if child.type in _INLINE_TEXT:
            parts.append(child.content)
        elif child.type in _LINE_BREAKS:
            parts.append("\n")
    return "".join(parts).strip()
