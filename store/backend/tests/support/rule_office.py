"""现造的最小 Office 文件：部件、[Content_Types].xml 和关系文件都能改，正文是空的。"""

from __future__ import annotations

from collections.abc import Mapping

from tests.support.package_rules import Item, build_zip

RELATIONSHIPS = "application/vnd.openxmlformats-package.relationships+xml"
OFFICE = "application/vnd.openxmlformats-officedocument."
MAIN_PARTS = {
    ".docx": ("word/document.xml", f"{OFFICE}wordprocessingml.document.main+xml"),
    ".xlsx": ("xl/workbook.xml", f"{OFFICE}spreadsheetml.sheet.main+xml"),
    ".pptx": ("ppt/presentation.xml", f"{OFFICE}presentationml.presentation.main+xml"),
}
_NAMESPACE = "http://schemas.openxmlformats.org/package/2006"
_RELATION_TYPES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'


def content_types(overrides: Mapping[str, str], *, prolog: str = "") -> bytes:
    """overrides：部件名 → 类型。prolog 放在根元素前面。"""
    parts = "".join(
        f'<Override PartName="/{name}" ContentType="{kind}"/>' for name, kind in overrides.items()
    )
    return (
        f'{_HEAD}{prolog}<Types xmlns="{_NAMESPACE}/content-types">'
        f'<Default Extension="rels" ContentType="{RELATIONSHIPS}"/>'
        f'<Default Extension="xml" ContentType="application/xml"/>{parts}</Types>'
    ).encode()


def relationship(kind: str, target: str, mode: str | None = None) -> str:
    """一条关系。kind 是类型的最后一段；mode 为空时不写 TargetMode。"""
    given = "" if mode is None else f' TargetMode="{mode}"'
    return f'<Relationship Id="rId1" Type="{_RELATION_TYPES}/{kind}" Target="{target}"{given}/>'


def relationships(*items: str, head: str = _HEAD) -> bytes:
    """一份关系文件。head 是根元素前面的部分。"""
    body = f'<Relationships xmlns="{_NAMESPACE}/relationships">{"".join(items)}</Relationships>'
    return f"{head}{body}".encode()


def office_file(
    extension: str,
    *,
    parts: Mapping[str, str] | None = None,
    files: Mapping[str, bytes] | None = None,
    types: bytes | None = None,
    without: str = "",
) -> bytes:
    """parts 是多出来的部件，名字 → 类型；files 是直接放进去的文件，名字 → 内容，同名的盖掉原来的。

    types 直接指定 [Content_Types].xml；without 去掉一个。
    """
    name, kind = MAIN_PARTS[extension]
    overrides = {name: kind} | dict(parts or {})
    contents = {
        "[Content_Types].xml": content_types(overrides) if types is None else types,
        "_rels/.rels": relationships(relationship("officeDocument", name)),
        **{part: b"<empty/>" for part in overrides},
        **dict(files or {}),
    }
    return build_zip(Item(part, body) for part, body in contents.items() if part != without)
