"""Office 文件：符合 OOXML 结构，不带宏和嵌入对象，不引用外部内容（docs/design/store-v1.md 3.5）。

文件都在这里现造，正文是空的；外部地址用 .test 域名，只查写法，不访问。
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from app.packages import rules
from app.packages.rules import limits
from tests.support.package_rules import Item, build_zip, package_zip
from tests.support.rule_office import (
    MAIN_PARTS,
    OFFICE,
    content_types,
    office_file,
    relationship,
    relationships,
)

pytestmark = [pytest.mark.unit, pytest.mark.security]

ASSETS = "skills/douyin-publisher/assets"
SETTINGS = "word/_rels/settings.xml.rels"
TEMPLATE = "https://templates.test/report.dotx"
NOT_OFFICE = "不是合规的 Office 文件，或者设了打开密码"
MACRO = "Office 文件不能带宏"
EMBEDDED = "Office 文件不能带嵌入对象"
EXTERNAL = "Office 文件不能引用外部的模板、图片或对象"


def _messages(*contents: bytes, extension: str = ".docx") -> list[str]:
    """每个文件放进 assets/ 查一遍，返回说明。错误码和位置在这里核对。"""
    items = [
        Item(f"{ASSETS}/f{index}{extension}", content) for index, content in enumerate(contents)
    ]
    try:
        rules.inspect_package(package_zip("skill", *items))
    except rules.PackageRejected as exc:
        assert {issue.code for issue in exc.issues} == {
            rules.IssueCode.PACKAGE_FILE_TYPE_NOT_ALLOWED
        }
        assert {issue.path for issue in exc.issues} <= {item.name for item in items}
        return [issue.message for issue in exc.issues]
    return []


def _with_rels(*items: str, name: str = SETTINGS, extension: str = ".docx") -> list[str]:
    content = office_file(extension, files={name: relationships(*items)})
    return _messages(content, extension=extension)


# ---------------------------------------------------------------- 结构


@pytest.mark.parametrize("extension", MAIN_PARTS)
def test_ordinary_files(extension: str) -> None:
    parts = {"word/styles.xml": f"{OFFICE}wordprocessingml.styles+xml", "word/media/a.png": "x"}
    assert _messages(office_file(extension), extension=extension) == []
    assert _messages(office_file(extension, parts=parts), extension=extension) == []


@pytest.mark.parametrize(
    "content",
    [
        office_file(".docx", without="[Content_Types].xml"),
        office_file(".docx", without="_rels/.rels"),
        office_file(".docx", types=b"<Types"),
        office_file(".docx", types=b""),
        office_file(".docx") + b"tail",
        office_file(".docx", files={"WORD/Document.xml": b"<empty/>"}),
        office_file(".docx", files={"word/%64ocument.xml": b"<empty/>"}),
        office_file(".docx", files={f"{SETTINGS}/[0].last.piece": relationships()}),
        build_zip([Item("a.txt", b"text")]),
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512,  # 设了打开密码，或者旧格式
    ],
)
def test_structure(content: bytes) -> None:
    """最后几份：部件名忽略大小写、解开百分号编码后重名，部件分段存放，不是 OOXML。"""
    assert _messages(content) == [NOT_OFFICE]


@pytest.mark.parametrize(
    "content",
    [
        office_file(".xlsx"),
        office_file(".docx", types=content_types({})),
        # 带宏的主部件类型不同，改成 .docx 的扩展名也收不了
        office_file(
            ".docx",
            types=content_types(
                {"word/document.xml": "application/vnd.ms-word.document.macroEnabled.main+xml"}
            ),
        ),
    ],
)
def test_main_type(content: bytes) -> None:
    assert _messages(content) == ["内容和扩展名不符"]


# ---------------------------------------------------------------- 宏和嵌入对象


@pytest.mark.parametrize("extension", MAIN_PARTS)
@pytest.mark.parametrize(
    ("part", "kind", "message"),
    [
        ("vbaProject.bin", "application/vnd.ms-office.vbaProject", MACRO),
        ("renamed.bin", "application/vnd.ms-office.vbaProject", MACRO),
        ("vbaProject.bin", "application/octet-stream", MACRO),
        ("word/%76baProject.bin", "application/octet-stream", MACRO),
        ("word/vbaData.xml", "application/vnd.ms-word.vbaData+xml", MACRO),
        ("xl/macrosheets/sheet1.xml", "application/vnd.ms-excel.macrosheet+xml", MACRO),
        ("word/embeddings/file1.bin", "application/octet-stream", EMBEDDED),
        ("word/embeddings/book.xlsx", "application/octet-stream", EMBEDDED),
        ("other.bin", f"{OFFICE}oleObject", EMBEDDED),
        ("word/activeX/activeX1.xml", "application/vnd.ms-office.activeX+xml", EMBEDDED),
    ],
)
def test_macros_and_embedded_objects(extension: str, part: str, kind: str, message: str) -> None:
    content = office_file(extension, parts={part: kind})
    assert _messages(content, extension=extension) == [message]


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("package", EMBEDDED),
        ("oleObject", EMBEDDED),
        ("control", EMBEDDED),
        ("aFChunk", EMBEDDED),
        ("vbaProject", MACRO),
    ],
)
def test_renamed_parts_are_found_by_their_relationship(kind: str, message: str) -> None:
    """部件改了名字、声明成普通类型：关系的类型还在，Office 靠它认。"""
    item = relationship(kind, "media/data.bin")
    assert _with_rels(item, name="word/_rels/document.xml.rels") == [message]


# ---------------------------------------------------------------- 外部的关系


@pytest.mark.parametrize("extension", MAIN_PARTS)
@pytest.mark.parametrize(
    "name",
    [
        "_rels/.rels",
        "word/_rels/document.xml.rels",
        SETTINGS,
        "xl/worksheets/_rels/sheet1.xml.rels",
        "customXml/_rels/item1.xml.rels",
        "WORD/_RELS/HEADER1.XML.RELS",
        "word/_rels/footer1.xml.%72els",
    ],
)
def test_every_relationship_file_is_checked(extension: str, name: str) -> None:
    item = relationship("attachedTemplate", TEMPLATE, "External")
    assert _with_rels(item, name=name, extension=extension) == [EXTERNAL]


@pytest.mark.parametrize("kind", ["attachedTemplate", "image", "externalLinkPath", "frame", "x"])
def test_external_relationships(kind: str) -> None:
    """只有超链接能指向外面。前面有几条合规的，也不影响。"""
    links = [relationship("styles", "styles.xml"), relationship("hyperlink", TEMPLATE, "External")]
    assert _with_rels(*links) == []
    assert _with_rels(*links, relationship(kind, TEMPLATE, "External")) == [EXTERNAL]
    assert _with_rels(relationship(kind, "report.dotx", "External")) == [EXTERNAL]


@pytest.mark.parametrize(
    "mode", ["external", "EXTERNAL", " External ", "", "Other", "&#69;xternal"]
)
def test_anything_but_internal_counts_as_external(mode: str) -> None:
    assert _with_rels(relationship("image", "media/a.png", mode)) == [EXTERNAL]


@pytest.mark.parametrize("mode", [None, "Internal"])
@pytest.mark.parametrize(
    ("target", "ok"),
    [
        ("styles.xml", True),
        ("../media/a.png", True),
        ("/word/document.xml", True),
        ("#Sheet1!A1", True),
        ("NULL", True),
        (TEMPLATE, False),
        ("HTTPS://templates.test/a.png", False),
        (" https://templates.test/a.png", False),
        ("file:///C:/a.png", False),
        ("C:\\a.png", False),
        ("//templates.test/share/a.png", False),
        ("\\\\templates.test\\share\\a.png", False),
    ],
)
def test_internal_relationship_with_a_full_address(mode: str | None, target: str, ok: bool) -> None:
    """写成内部的关系，目标却是完整的地址。"""
    assert _with_rels(relationship("image", target, mode)) == ([] if ok else [EXTERNAL])


@pytest.mark.parametrize("target", [TEMPLATE, "mailto:someone@example.test", "#Sheet1!A1"])
def test_hyperlinks(target: str) -> None:
    for mode in (None, "Internal", "External"):
        assert _with_rels(relationship("hyperlink", target, mode)) == []


def test_relationship_in_another_namespace() -> None:
    """不看元素名和命名空间：关系文件里只有关系。"""
    item = f'<x:Other xmlns:x="urn:x" Type="x" Target="{TEMPLATE}" TargetMode="External"/>'
    assert _with_rels(item) == [EXTERNAL]


# ---------------------------------------------------------------- XML


@pytest.mark.parametrize("where", ["[Content_Types].xml", SETTINGS])
@pytest.mark.parametrize(
    ("change", "ok"),
    [
        (lambda raw: b"\xef\xbb\xbf" + raw, True),
        (lambda raw: raw.replace(b"UTF-8", b"utf-8"), True),
        (lambda raw: raw.partition(b"?>")[2], True),
        (lambda raw: raw.replace(b"UTF-8", b"UTF-7"), False),
        (lambda raw: raw.replace(b"UTF-8", b"ISO-8859-1"), False),
        (lambda raw: raw.replace(b"UTF-8", b"UTF-16").decode().encode("utf-16"), False),
        (lambda raw: raw.replace(b"UTF-8", b"UTF-16").decode().encode("utf-16-le"), False),
        (lambda raw: raw.replace(b"?>", b"?><!DOCTYPE a>"), False),
        (lambda raw: raw.replace(b"?>", b'?><!DOCTYPE a [<!ENTITY b "c">]>'), False),
        (lambda raw: raw[:-1], False),
        (lambda raw: raw + b"<more/>", False),
        (lambda raw: raw.replace(b"/>", b"\xff/>", 1), False),
        (lambda raw: raw.replace(b"/>", b"\x00/>", 1), False),
        (lambda _: b"", False),
        (lambda _: b"text", False),
    ],
)
def test_xml(where: str, change: Callable[[bytes], bytes], ok: bool) -> None:
    """只收 UTF-8、没有 DTD 的 XML。声明成别的编码，别的程序会读出另一份内容。"""
    raw = {
        "[Content_Types].xml": content_types({"word/document.xml": MAIN_PARTS[".docx"][1]}),
        SETTINGS: relationships(relationship("styles", "styles.xml")),
    }[where]
    content = office_file(".docx", files={where: change(raw)})
    assert _messages(content) == ([] if ok else [NOT_OFFICE])


# ---------------------------------------------------------------- 整个包合计的上限


def _padded(size: int) -> bytes:
    """要解析的 XML 正好这么多字节：第三份用空白补足。"""
    types = content_types({"word/document.xml": MAIN_PARTS[".docx"][1]})
    root = relationships(relationship("officeDocument", "word/document.xml"))
    rest = b"<a>".ljust(size - len(types) - len(root) - 4) + b"</a>"
    return office_file(".docx", files={"_rels/.rels": root, SETTINGS: rest}, types=types)


@pytest.mark.parametrize("over", [0, 1])
def test_total_size_of_the_xml(over: int) -> None:
    half = limits.OFFICE_XML_MAX_BYTES // 2
    found = _messages(_padded(half), _padded(half + over))
    assert found == (["Office 文件的关系和类型声明太多，整个包合计最多 16 MiB"] if over else [])


def test_refused_file_does_not_use_up_the_limit() -> None:
    """太大的那份报一处，后面正常的不受影响。"""
    ordinary = office_file(".docx")
    assert len(_messages(ordinary, _padded(limits.OFFICE_XML_MAX_BYTES), ordinary)) == 1


@pytest.mark.parametrize("over", [0, 1])
def test_total_number_of_parts(over: int) -> None:
    def document(count: int) -> bytes:
        return office_file(".docx", files={f"p{index}": b"" for index in range(count - 3)})

    half = limits.OFFICE_PARTS_MAX // 2
    found = _messages(document(half), document(half + over))
    assert found == (["Office 文件的部件太多，整个包合计最多 20000 个"] if over else [])
