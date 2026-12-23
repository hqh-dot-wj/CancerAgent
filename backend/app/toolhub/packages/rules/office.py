"""Office 文件（docs/design/store-v1.md 3.5）：符合 OOXML 结构，不带宏和嵌入对象，不引用外部内容。

核对压缩包的结构、部件的名字、[Content_Types].xml 里声明的类型和各部件的关系，不解析正文：

- 部件是什么由声明的类型和关系的类型决定，名字可以随便起，所以三样都查；
- 除了超链接，关系不能指向文件外面：外部的模板、图片和对象，Office 一打开文件就会去取。

XML 用 expat 直接解析，遇到 DTD 就拒绝：没有 DTD 就没有实体，不会展开，也不会去读外部文件。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from urllib.parse import unquote
from xml.parsers import expat

from .archive import ArchiveEntry, ArchiveInvalid, TooManyEntries, parse_archive, read_entry
from .limits import OFFICE_PARTS_MAX, OFFICE_XML_MAX_BYTES, shown_size
from .text import decode_text

OFFICE_MAIN_TYPES: Mapping[str, str] = {
    extension: f"application/vnd.openxmlformats-officedocument.{name}.main+xml"
    for extension, name in {
        ".docx": "wordprocessingml.document",
        ".xlsx": "spreadsheetml.sheet",
        ".pptx": "presentationml.presentation",
    }.items()
}
_CONTENT_TYPES = "[Content_Types].xml"
_ROOT_RELATIONSHIPS = "_rels/.rels"
_RELATIONSHIPS = ".rels"
_PIECE = ".piece"  # 部件可以拆成几段存放，那样就看不到完整的关系文件，不收
_NAMESPACE = "http://schemas.openxmlformats.org/package/2006/content-types"
_DECLARATIONS = frozenset({f"{_NAMESPACE} Default", f"{_NAMESPACE} Override"})
_UTF8 = "utf-8"
# 部件名、声明的类型、关系的类型里出现这些字样的，就是宏、控件或嵌入对象，比较时都转成小写
_MACROS = ("vbaproject", "vbadata", "macrosheet", "macroenabled")
_EMBEDDED = (
    *("/embeddings/", "oleobject", "activex"),
    *("/relationships/control", "/relationships/package", "/afchunk"),
)
_HYPERLINK = "/hyperlink"
_INTERNAL = "Internal"
# 完整的地址：带协议名或盘符，或者以两个斜杠开头
_ABSOLUTE = re.compile(r"\s*(?:[a-z][a-z0-9+.-]*:|[/\\]{2})", re.IGNORECASE)


class _Refused(Exception):
    """不收的 Office 文件，说明给人看。"""


@dataclass(slots=True)
class _Document:
    """一个 Office 文件里读出来的东西。"""

    names: list[str]
    types: set[str] = field(default_factory=set)
    relations: set[str] = field(default_factory=set)
    has_external: bool = False

    def add_type(self, name: str, attributes: dict[str, str]) -> None:
        if name in _DECLARATIONS:
            self.types.add(attributes.get("ContentType", ""))

    def add_relationship(self, _: str, attributes: dict[str, str]) -> None:
        """不看元素名：关系文件里只有关系。"""
        self.relations.add(attributes.get("Type", ""))
        self.has_external = self.has_external or _is_external(attributes)

    def mentions(self, marks: Iterable[str]) -> bool:
        words = [f"/{name}" for name in self.names]
        words += [word.lower() for word in (*self.types, *self.relations)]
        return any(mark in word for mark in marks for word in words)


class OfficeRules:
    """查一个包里的 Office 文件。

    部件数和要读的 XML 按整个包合计设上限：压缩过的 Office 文件很小，一个包里能放几百个，单个文件的
    上限挡不住很长的检查时间。
    """

    def __init__(self) -> None:
        self._parts_left = OFFICE_PARTS_MAX
        self._xml_left = OFFICE_XML_MAX_BYTES

    def problem(self, content: bytes, extension: str) -> str | None:
        """不合规时返回说明。extension 是小写的 .docx、.xlsx 或 .pptx。"""
        try:
            document = self._read(content)
        except _Refused as exc:
            return str(exc)
        except (ArchiveInvalid, expat.ExpatError):
            return "不是合规的 Office 文件，或者设了打开密码"
        if OFFICE_MAIN_TYPES[extension] not in document.types:
            return "内容和扩展名不符"
        if document.mentions(_MACROS):
            return "Office 文件不能带宏"
        if document.mentions(_EMBEDDED):
            return "Office 文件不能带嵌入对象"
        return "Office 文件不能引用外部的模板、图片或对象" if document.has_external else None

    def _read(self, content: bytes) -> _Document:
        entries = self._entries(content)
        found = {entry.name: entry for entry in entries}
        if _CONTENT_TYPES not in found or _ROOT_RELATIONSHIPS not in found:
            raise ArchiveInvalid("缺少 Office 文件必需的部件")
        # 部件名不分大小写，也可以写成百分号编码
        document = _Document([unquote(entry.name).lower() for entry in entries])
        if len(set(document.names)) != len(entries):
            raise ArchiveInvalid("有重复的部件名")
        self._parse(content, found[_CONTENT_TYPES], document.add_type)
        for entry, name in zip(entries, document.names, strict=True):
            if name.endswith(_PIECE):
                raise ArchiveInvalid("部件不能分段存放")
            if name.endswith(_RELATIONSHIPS):
                self._parse(content, entry, document.add_relationship)
        return document

    def _entries(self, content: bytes) -> tuple[ArchiveEntry, ...]:
        try:
            entries = parse_archive(content, entries_max=self._parts_left)
        except TooManyEntries as exc:
            message = f"Office 文件的部件太多，整个包合计最多 {OFFICE_PARTS_MAX} 个"
            raise _Refused(message) from exc
        self._parts_left -= len(entries)
        return entries

    def _parse(
        self,
        content: bytes,
        entry: ArchiveEntry,
        on_element: Callable[[str, dict[str, str]], None],
    ) -> None:
        """逐个元素交给 on_element。

        传给 expat 的是文字，按 UTF-8 读；声明成别的编码的不收，不然别的程序会读出另一份内容。
        """
        if entry.size > self._xml_left:
            limit = shown_size(OFFICE_XML_MAX_BYTES)
            raise _Refused(f"Office 文件的关系和类型声明太多，整个包合计最多 {limit}")
        self._xml_left -= entry.size
        text = decode_text(read_entry(content, entry))
        if text is None:
            raise ArchiveInvalid("XML 要是 UTF-8")
        parser = expat.ParserCreate(namespace_separator=" ")
        parser.StartElementHandler = on_element
        parser.StartDoctypeDeclHandler = _refuse_doctype
        parser.XmlDeclHandler = _check_encoding
        parser.Parse(text, True)


def _refuse_doctype(*_: object) -> None:
    raise ArchiveInvalid("XML 里不能有 DTD")


def _check_encoding(_: str, encoding: str | None, __: int) -> None:
    if encoding is not None and encoding.lower() != _UTF8:
        raise ArchiveInvalid("XML 要是 UTF-8")


def _is_external(attributes: Mapping[str, str]) -> bool:
    """关系指向文件外面。超链接不算：点了才会打开。

    TargetMode 不写就是 Internal；写的是 Internal、目标却是完整的地址，也算外部。
    """
    if attributes.get("Type", "").endswith(_HYPERLINK):
        return False
    internal = attributes.get("TargetMode", _INTERNAL) == _INTERNAL
    return not internal or _ABSOLUTE.match(attributes.get("Target", "")) is not None
