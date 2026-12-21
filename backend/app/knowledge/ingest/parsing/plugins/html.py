"""HTML 插件：BeautifulSoup 的 html.parser；丢掉 script、style、noscript、template，按标签出块。

h1–h6 出标题，p 出段落，li 出列表项，table 出表格（caption 出图注），pre 出代码，figcaption 出图注；
div 这类容器里散落的文字按段落收集；img 只登记计数（figures.py），不出块。
遍历用显式栈，层层嵌套的页面也不会把递归撑爆。
"""

from __future__ import annotations

import codecs
import contextlib
import logging
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup
from bs4.dammit import EncodingDetector
from bs4.element import NavigableString, PageElement, Tag

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.figures import FigureCollector, image_source
from app.knowledge.ingest.parsing.ir import Block, BlockKind, ParsedDocument
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits, TextBudget
from app.knowledge.ingest.parsing.plugins.markdown import markdown_table
from app.knowledge.ingest.parsing.plugins.text import TextPlugin, decode_text

__all__ = ["HtmlPlugin"]

logger = logging.getLogger(__name__)

_DROPPED = ["script", "style", "noscript", "template"]
_HEADINGS = {f"h{level}": level for level in range(1, 7)}
# 这些标签前后断开成不同的块；其余标签（span、a、strong……）的文字接在一起
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "body",
        "dd",
        "details",
        "dialog",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "header",
        "hgroup",
        "hr",
        "html",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "section",
        "summary",
        "ul",
    }
)
_CONTAINER_KINDS = {"li": BlockKind.LIST_ITEM, "figcaption": BlockKind.CAPTION}
_BOMS = (codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)  # UTF-32 的 BOM 也以它们开头
# <meta> 声明 GB2312、GBK 的页面常混着它们装不下的字，按超集 GB18030 解码
_SUPERSETS = {"gb2312": "gb18030", "gbk": "gb18030"}
_SPACES = re.compile(r"\s+")
_TEXT = TextPlugin()


@dataclass(frozen=True, slots=True)
class _Restore:
    """块级容器结束的标记：先把攒下的文字出块，再恢复进入容器之前的块类型。"""

    kind: BlockKind


_Node = PageElement | _Restore


class HtmlPlugin:
    name = "html"
    extensions = frozenset({".html", ".htm"})

    def matches(self, head: bytes) -> bool:
        """HTML 没有固定魔数：像文本，并且开头能看到标签。"""
        return _TEXT.matches(head) and b"<" in head

    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument:
        _ = filename
        try:
            return _parse(data, limits)
        except ParseError:
            raise
        except Exception as exc:
            logger.warning("HTML 解析失败", exc_info=True)
            raise ParseError(DocumentErrorCode.PARSE_FAILED, "无法解析这个 HTML 文件") from exc


def _parse(data: bytes, limits: ParseLimits) -> ParsedDocument:
    soup = BeautifulSoup(_decode_html(data), "html.parser")
    for tag in soup.find_all(_DROPPED):
        if not tag.decomposed:  # 嵌在另一个被丢掉的标签里时已随之销毁
            tag.decompose()
    body = soup.find("body")
    walker = _Walker(limits)
    blocks = tuple(walker.run(body or soup))
    return ParsedDocument(
        blocks=blocks,
        page_count=None,
        figures=walker.figures.finish(),
        figure_images=walker.figures.kept_images(),
    )


def _decode_html(data: bytes) -> str:
    """BOM 优先，其次 <meta> 声明的编码；都没有，或声明的编码解不开，再按纯文本的办法判断。"""
    encoding = _declared_encoding(data)
    if encoding is not None:
        with contextlib.suppress(UnicodeDecodeError):
            return data.decode(encoding)
    return decode_text(data)


def _declared_encoding(data: bytes) -> str | None:
    if data.startswith(_BOMS):
        return None
    declared = EncodingDetector.find_declared_encoding(data, is_html=True)
    if not declared:
        return None
    try:
        name = codecs.lookup(declared).name
    except LookupError:
        return None
    # 按 HTML 规范，字节流里能读到的 <meta> 不可能真是 UTF-16/32，这种声明不作数
    if name.startswith(("utf-16", "utf-32")):
        return None
    return _SUPERSETS.get(name, name)


class _Walker:
    def __init__(self, limits: ParseLimits) -> None:
        self._budget = TextBudget(limits)
        self._blocks: list[Block] = []
        self._pending: list[str] = []
        self._kind = BlockKind.PARAGRAPH
        self.figures = FigureCollector(limits, web=True)

    def run(self, root: Tag) -> list[Block]:
        stack: list[_Node] = list(reversed(root.contents))
        while stack:
            node = stack.pop()
            if isinstance(node, _Restore):
                self._emit_pending()
                self._kind = node.kind
            elif isinstance(node, Tag):
                stack.extend(self._enter(node))
            elif type(node) is NavigableString:  # 注释、CDATA、文档类型声明等子类不是正文
                self._pending.append(_SPACES.sub(" ", node))
        self._emit_pending()
        return self._blocks

    def _enter(self, tag: Tag) -> list[_Node]:
        """返回要压栈的子节点；整块输出的标签不再往下走，里面的图片在出块之后登记。"""
        level = _HEADINGS.get(tag.name)
        if level is not None:
            self._add(BlockKind.HEADING, _squash(tag.get_text()), level)
            self._images_within(tag)
        elif tag.name == "table":
            self._table(tag)
            self._images_within(tag)
        elif tag.name == "pre":
            self._add(BlockKind.CODE, tag.get_text().strip("\n"))
        elif tag.name == "br":
            self._pending.append("\n")
        elif tag.name == "img":
            self._image(tag)
        else:
            return self._descend(tag)
        return []

    def _descend(self, tag: Tag) -> list[_Node]:
        children: list[_Node] = list(reversed(tag.contents))
        if tag.name not in _BLOCK_TAGS:
            return children
        self._emit_pending()
        restore = _Restore(self._kind)
        self._kind = _CONTAINER_KINDS.get(tag.name, self._kind)
        return [restore, *children]  # 栈底放结束标记：子节点都处理完才轮到它

    def _image(self, tag: Tag) -> None:
        """图片排在它所在的块之后：前面攒着的文字稍后会出成一块，位置要算上它。"""
        waiting = 1 if "".join(self._pending).strip() else 0
        self.figures.add_source(image_source(tag.attrs), position=len(self._blocks) + waiting)

    def _images_within(self, tag: Tag) -> None:
        for image in tag.find_all("img"):
            self.figures.add_source(image_source(image.attrs), position=len(self._blocks))

    def _table(self, table: Tag) -> None:
        caption = table.find("caption", recursive=False)
        if caption is not None:
            self._add(BlockKind.CAPTION, _squash(caption.get_text(" ")))
        self._add(BlockKind.TABLE, markdown_table(_table_rows(table)))

    def _add(self, kind: BlockKind, text: str, level: int = 0) -> None:
        self._emit_pending()
        if text:
            self._blocks.append(Block(kind, self._budget.take(text), level=level))

    def _emit_pending(self) -> None:
        lines = (_squash(line) for line in "".join(self._pending).split("\n"))
        text = "\n".join(line for line in lines if line)
        self._pending.clear()
        if text:
            self._blocks.append(Block(self._kind, self._budget.take(text)))


def _table_rows(table: Tag) -> list[list[str]]:
    """只取属于这张表的行：嵌套表格的文字已经算进外层单元格。"""
    rows: list[list[str]] = []
    for row in table.find_all("tr"):
        if row.find_parent("table") is table:
            cells = [
                _squash(cell.get_text(" ")) for cell in row.find_all(["th", "td"], recursive=False)
            ]
            if any(cells):
                rows.append(cells)
    return rows


def _squash(text: str) -> str:
    return " ".join(text.split())
