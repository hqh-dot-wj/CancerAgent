"""Markdown 插件：按 markdown-it-py 的 token 流出标题、段落、列表项、代码块、表格。

这里也放各插件共用的 markdown_table：块结构里的表格一律是 Markdown 表格文本。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Sequence

from bs4 import BeautifulSoup
from bs4.element import Tag
from markdown_it import MarkdownIt
from markdown_it.token import Token

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.figures import FigureCollector, image_source
from app.knowledge.ingest.parsing.ir import Block, BlockKind, ParsedDocument
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits, TextBudget
from app.knowledge.ingest.parsing.plugins.text import TextPlugin, decode_text

__all__ = ["MarkdownPlugin", "alt_text", "markdown_table"]

logger = logging.getLogger(__name__)

_PARSER = MarkdownIt("commonmark", {"html": True}).enable("table")
_TEXT = TextPlugin()
# 开头的 YAML 元数据不是正文；不去掉的话会被当成 setext 标题，污染后面所有段落的标题路径
_FRONT_MATTER = re.compile(r"\A---[ \t]*\n.*?\n(?:---|\.\.\.)[ \t]*(?:\n|\Z)", re.DOTALL)
_INLINE_TEXT = frozenset({"text", "code_inline"})
_LINE_BREAKS = frozenset({"softbreak", "hardbreak"})  # 换行留给清洗阶段按中英文规则合并
_HTML_NOISE = ["script", "style", "noscript", "template"]
# 内嵌 data URI 的图片：URI 里常有空格和括号（公众号的懒加载占位图就是），解析器认不出来，
# 整段几百字会被当成正文。解析前先换成短地址，右括号按配对找
_DATA_IMAGE = re.compile(r"!\[([^\]\n]*)\]\(\s*data:", re.IGNORECASE)
_DATA_SCHEME = "data:"
_PARKED = "kb-figure:"
_PARKED_REF = re.compile(re.escape(_PARKED) + r"(\d+)")
_ALT_UNSAFE = re.compile(r"[\[\]\\]")
_IMG_TAG = "<img"
# 编辑器、公众号自动填的替代文字，说明不了图片内容
_GENERIC_ALT = frozenset(
    {"图片", "图", "图像", "插图", "截图", "image", "img", "picture", "photo", "screenshot"}
)
_FILE_NAME_ALT = re.compile(r"\S+\.(?:png|jpe?g|gif|webp|bmp|svg|tiff?)", re.IGNORECASE)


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
    parked: list[str] = []
    walker = _Walker(parked, limits)
    for token in _PARSER.parse(_park_data_images(_FRONT_MATTER.sub("", text, count=1), parked)):
        walker.feed(token)
    return ParsedDocument(
        blocks=tuple(walker.blocks),
        page_count=None,
        figures=walker.figures.finish(),
        figure_images=walker.figures.kept_images(),
    )


class _Walker:
    """按 token 顺序出块：inline token 归谁，由它前面的 heading_open、th/td、列表层数决定。

    图片登记在它所在的块之后；表格里的图等整张表出块后再登记。
    """

    def __init__(self, parked: Sequence[str], limits: ParseLimits) -> None:
        self.blocks: list[Block] = []
        self.figures = FigureCollector(limits, web=True)
        self._parked = parked
        self._list_depth = 0
        self._heading = 0
        self._rows: list[list[str]] | None = None
        self._table_images: list[str] = []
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

    def _add_figures(self, sources: Iterable[str]) -> None:
        for source in sources:
            self.figures.add_source(source, position=len(self.blocks))

    def _open_heading(self, token: Token) -> None:
        self._heading = int(token.tag[1:])  # tag 是 h1–h6

    def _enter_item(self, token: Token) -> None:
        self._list_depth += 1

    def _leave_item(self, token: Token) -> None:
        self._list_depth -= 1

    def _inline(self, token: Token) -> None:
        text = _inline_text(token)
        images = _image_sources(token, self._parked)
        level, self._heading = self._heading, 0
        if self._rows is not None:
            if self._rows:
                self._rows[-1].append(text)
            self._table_images.extend(images)
            return
        if level:
            self._add(BlockKind.HEADING, " ".join(text.split()), level)
        else:
            self._add(BlockKind.LIST_ITEM if self._list_depth else BlockKind.PARAGRAPH, text)
        self._add_figures(images)

    def _code(self, token: Token) -> None:
        self._add(BlockKind.CODE, _unpark(token.content, self._parked).strip("\n"))

    def _open_table(self, token: Token) -> None:
        self._rows = []

    def _open_row(self, token: Token) -> None:
        if self._rows is not None:
            self._rows.append([])

    def _close_table(self, token: Token) -> None:
        rows, self._rows = self._rows or [], None
        if any(any(row) for row in rows):
            self._add(BlockKind.TABLE, markdown_table(rows))
        images, self._table_images = self._table_images, []
        self._add_figures(images)

    def _html(self, token: Token) -> None:
        soup = BeautifulSoup(token.content, "html.parser")
        for tag in soup.find_all(_HTML_NOISE):
            if not tag.decomposed:
                tag.decompose()
        self._add(BlockKind.PARAGRAPH, " ".join(soup.get_text(" ").split()))
        self._add_figures(image_source(tag.attrs) for tag in soup.find_all("img"))


def alt_text(alt: str) -> str:
    """图片的替代文字：自动填的「图片」、文件名这类说明不了内容，返回空串。"""
    text = " ".join(alt.split())
    if text.casefold() in _GENERIC_ALT or _FILE_NAME_ALT.fullmatch(text):
        return ""
    return text


def _closing_paren(text: str, start: int) -> int:
    """data URI 从 start 开始，找配对的右括号，返回它后面的位置；到行尾还没配上就截到行尾。"""
    line_end = text.find("\n", start)
    stop = len(text) if line_end < 0 else line_end
    depth = 1
    for index in range(start, stop):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if not depth:
                return index + 1
    return stop


def _park_data_images(text: str, parked: list[str]) -> str:
    """内嵌 data URI 的图片换成 ![替代文字](kb-figure:序号)，URI 本身放进 parked。

    换下来的写法解析器一定认得出是图片；替代文字去掉方括号和反斜杠，免得括号配不上。
    """
    parts: list[str] = []
    done = 0  # 原文里已经处理到的位置
    for match in _DATA_IMAGE.finditer(text):
        if match.start() < done:
            continue
        uri_start = match.end() - len(_DATA_SCHEME)
        end = _closing_paren(text, match.end())
        closed = text[end - 1 : end] == ")"
        parked.append(text[uri_start : end - 1 if closed else end])
        alt = _ALT_UNSAFE.sub("", alt_text(match.group(1)))
        parts += [text[done : match.start()], f"![{alt}]({_PARKED}{len(parked) - 1})"]
        done = end
    parts.append(text[done:])
    return "".join(parts)


def _unpark(text: str, parked: Sequence[str]) -> str:
    """代码块里的图片写法不是图片：把换下来的 data URI 原样放回去。"""
    return _PARKED_REF.sub(lambda match: _parked_uri(match.group(0), parked), text)


def _parked_uri(source: str, parked: Sequence[str]) -> str:
    """kb-figure:序号 换回 data URI；不是换下来的地址原样返回。"""
    match = _PARKED_REF.fullmatch(source)
    index = int(match.group(1)) if match else len(parked)
    return parked[index] if index < len(parked) else source


def _image_sources(token: Token, parked: Sequence[str]) -> list[str]:
    """inline token 里的图片地址：Markdown 图片语法，以及行内 HTML 的 <img>。"""
    sources: list[str] = []
    for child in token.children or ():
        if child.type == "image":
            sources.append(_parked_uri(str(child.attrs.get("src") or ""), parked))
        elif child.type == "html_inline" and child.content.lstrip().lower().startswith(_IMG_TAG):
            tag = BeautifulSoup(child.content, "html.parser").find("img")
            sources.append(image_source(tag.attrs) if isinstance(tag, Tag) else "")
    return sources


def _inline_text(token: Token) -> str:
    """只留文字：强调、链接这些标记去掉，行内 HTML 标签去掉、标签里的文字留下。

    图片只留有意义的替代文字（image 的 content 就是替代文字）。
    """
    parts: list[str] = []
    for child in token.children or ():
        if child.type == "image":
            parts.append(alt_text(child.content))
        elif child.type in _INLINE_TEXT:
            parts.append(child.content)
        elif child.type in _LINE_BREAKS:
            parts.append("\n")
    return "".join(parts).strip()
