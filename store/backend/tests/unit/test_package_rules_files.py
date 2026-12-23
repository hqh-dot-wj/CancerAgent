"""包里的路径、条目类型和文件内容（docs/design/store-v1.md 3.5）。"""

from __future__ import annotations

import stat

import pytest

from tests.support.package_rules import Item, build_zip, package_items, package_zip
from tests.support.rule_images import SIGNATURE, chunk, header, pixels, png
from tests.support.rule_issues import Found, package_issues
from tests.support.rule_office import office_file

pytestmark = [pytest.mark.unit, pytest.mark.security]

ASSETS = "skills/douyin-publisher/assets"
NOTES = "src/text_tools/notes.txt"


def _function_issues(*items: Item) -> Found:
    return package_issues(package_zip("function", *items))


def _asset_issues(name: str, content: bytes) -> Found:
    return package_issues(package_zip("skill", Item(f"{ASSETS}/{name}", content)))


# ---------------------------------------------------------------- 路径


@pytest.mark.parametrize(
    "path",
    [
        "../outside.py",
        "src/..",
        "src/./a.py",
        "src//a.py",
        "/src/a.py",
        "//host/share/a.py",
        "C:/a.py",
        "src/c:a.py",
        "src\\a.py",
        "\\\\host\\share",
        "src/a\n.py",
        "src/a\x00.py",
        "src/a\x7f.py",
        "src/a\u200b.py",
        "src/a\u202egnp.py",
        "src/a\u2028.py",
        "src/a\ue000.py",
        "src/cafe\u0301.py",
        "src/\ufb01le\u0301.py",
        ".",
        "/",
    ],
    ids=ascii,
)
def test_invalid_path(path: str) -> None:
    codes = {code for code, _ in _function_issues(Item(path))}
    assert codes == {"PACKAGE_PATH_INVALID"}


@pytest.mark.parametrize(
    "path",
    ["src/数据/说明 (1).txt", "src/a..b.txt", "src/caf\u00e9.txt", "src/-a.txt"],
)
def test_valid_path(path: str) -> None:
    assert _function_issues(Item(path)) == []


def test_invisible_characters_are_escaped_in_the_report() -> None:
    issues = _function_issues(Item("src/a\u202egnp.py\n"))
    assert issues == [("PACKAGE_PATH_INVALID", "src/a\\u202egnp.py\\u000a")]


@pytest.mark.parametrize(
    ("raw", "flags", "shown"),
    [
        ("src/数据.txt".encode(), 0, "src/数据.txt"),
        ("src/数据.txt".encode("gbk"), 0, "src/\\xca\\xfd\\xbe\\xdd.txt"),
        ("src/数据.txt".encode("gbk"), 0x0800, "src/\\xca\\xfd\\xbe\\xdd.txt"),
    ],
)
def test_file_name_encoding(raw: bytes, flags: int, shown: str) -> None:
    """不是 ASCII 的文件名要有 UTF-8 标志，而且真是 UTF-8。"""
    head = {"flags": flags}
    issues = _function_issues(Item(raw, local=head, central=head))
    assert issues == [("PACKAGE_PATH_INVALID", shown)]


@pytest.mark.parametrize(
    ("paths", "clash"),
    [
        (["src/a/x.txt", "src/A/x.txt"], "src/A"),
        (["src/a/x.txt", "src/A/y.txt"], "src/A"),
        (["src/x.txt", "src/X.TXT"], "src/X.TXT"),
        (["src/stra\u00dfe.txt", "src/STRASSE.txt"], "src/STRASSE.txt"),
        (["src/a.txt", "src/a.txt/b.txt"], "src/a.txt"),
        (["src/a.txt/b.txt", "src/a.txt"], "src/a.txt"),
        (["src/a.txt", "src/a.txt/"], "src/a.txt"),
        (["SRC/a.txt"], "SRC"),
    ],
)
def test_clashing_paths(paths: list[str], clash: str) -> None:
    issues = _function_issues(*(Item(path) for path in paths))
    assert issues == [("PACKAGE_PATH_DUPLICATE", clash)]


# ---------------------------------------------------------------- 条目类型


@pytest.mark.parametrize(
    "kind", [stat.S_IFLNK, stat.S_IFCHR, stat.S_IFBLK, stat.S_IFIFO, stat.S_IFSOCK, 0o130000]
)
def test_special_files(kind: int) -> None:
    issues = _function_issues(Item(NOTES, b"target", mode=kind | 0o644))
    assert issues == [("PACKAGE_ENTRY_TYPE_NOT_ALLOWED", NOTES)]


@pytest.mark.parametrize("attributes", [0x08, 0x40, 0x400, 0x10])
def test_windows_attributes(attributes: int) -> None:
    """卷标、设备、重解析点，以及没有以 / 结尾的目录。"""
    issues = _function_issues(Item(NOTES, central={"attributes": attributes}))
    assert issues == [("PACKAGE_ENTRY_TYPE_NOT_ALLOWED", NOTES)]


@pytest.mark.parametrize("mode", [0, 0o100644, 0o104755, 0o100000])
def test_permission_bits_are_ignored(mode: int) -> None:
    assert _function_issues(Item(NOTES, b"text", mode=mode)) == []


@pytest.mark.parametrize(
    "item",
    [
        Item("src/data/", mode=0o100644),
        Item("src/data/", b"content"),
        Item("src/data/", b"content", mode=0o040755),
    ],
)
def test_directories_are_really_directories(item: Item) -> None:
    assert _function_issues(item) == [("PACKAGE_ENTRY_TYPE_NOT_ALLOWED", "src/data")]


def test_refused_entry_is_not_reported_as_missing() -> None:
    """入口模块是符号链接：只报类型，不再报缺文件。"""
    path = "src/text_tools/count.py"
    issues = _function_issues(Item(path, b"other.py", mode=0o120777))
    assert issues == [("PACKAGE_ENTRY_TYPE_NOT_ALLOWED", path)]


# ---------------------------------------------------------------- 文本


# 设计里写明的在前，自己补的在后
TEXT_NAMES = [
    *("a.md", "a.py", "a.json", "a.yaml", "a.yml", "a.toml", "a.txt", "a.csv", "a.xml", "a.html"),
    *("a.j2", "A.TXT", "a.jinja", "a.jinja2", "a.tmpl", "a.htm", "a.css", "a.tsv", "a.jsonl"),
    *("a.ini", "a.cfg", "a.sql", "a.rst", "a.pyi", "py.typed", "LICENSE", "NOTICE"),
]
OTHER_NAMES = [
    *("a.so", "a.pyd", "a.pyc", "a.pyo", "a.whl", "a.exe", "a.dll", "a.dylib", "a.zip", "a.gz"),
    *("a.tar", "a.7z", "a.jar", "a.bin", "a.sh", "a.js", "a.ts", "a.bat", "a.ps1", "a.svg"),
    *("a.ipynb", "a.pkl", "a.db", "a.docm", "a.xls", "a.doc", "a.ico", "Makefile", ".env"),
    *(".gitignore", "a.", "noext", "license", "...txt"),
]


@pytest.mark.parametrize("name", TEXT_NAMES)
def test_text_files(name: str) -> None:
    path = f"src/text_tools/{name}"
    assert _function_issues(Item(path, "文字\r\n".encode())) == []
    for content in (b"\xff\xfe", "文字".encode("gbk"), b"a\x00b", b"\xed\xa0\x80"):
        assert _function_issues(Item(path, content)) == [("PACKAGE_TEXT_NOT_UTF8", path)]


def test_byte_order_mark_is_allowed() -> None:
    assert _function_issues(Item(NOTES, b"\xef\xbb\xbftext")) == []


@pytest.mark.parametrize("name", OTHER_NAMES)
def test_other_extensions(name: str) -> None:
    for kind, path in (("function", f"src/text_tools/{name}"), ("skill", f"{ASSETS}/{name}")):
        issues = package_issues(package_zip(kind, Item(path, b"text")))
        assert issues == [("PACKAGE_FILE_TYPE_NOT_ALLOWED", path)]


@pytest.mark.parametrize(
    "path",
    [
        "src/__pycache__/a.txt",
        "src/text_tools/__PYCACHE__/a.txt",
        "src/.git/config.txt",
        "src/.DS_Store",
        "src/__pycache__/",
    ],
)
def test_forbidden_names(path: str) -> None:
    issues = _function_issues(Item(path))
    assert issues == [("PACKAGE_FILE_TYPE_NOT_ALLOWED", path.removesuffix("/"))]


# ---------------------------------------------------------------- 可执行文件和压缩包


@pytest.mark.parametrize(
    "head",
    [
        b"\x7fELF",
        b"\xfe\xed\xfa\xce",
        b"\xfe\xed\xfa\xcf",
        b"\xce\xfa\xed\xfe",
        b"\xcf\xfa\xed\xfe",
        b"\xca\xfe\xba\xbe",
        b"\xbe\xba\xfe\xca",
        b"MZ\x90\x00",
        b"PK\x03\x04",
        b"PK\x05\x06",
        b"\x1f\x8b\x08",
        b"BZh91AY&SY",
        b"\xfd7zXZ\x00",
        b"7z\xbc\xaf\x27\x1c",
        b"Rar!\x1a\x07\x00",
        b"\x28\xb5\x2f\xfd",
        b"a.txt".ljust(257, b"\x00") + b"ustar\x00",
    ],
    ids=ascii,
)
def test_disguised_files(head: bytes) -> None:
    """扩展名是文本或图片，内容其实是可执行文件或压缩包：只留文件头，后面是占位的 0。"""
    content = head + b"\x00" * 64
    assert _function_issues(Item(NOTES, content)) == [("PACKAGE_FILE_TYPE_NOT_ALLOWED", NOTES)]
    path = f"{ASSETS}/logo.png"
    assert _asset_issues("logo.png", content) == [("PACKAGE_FILE_TYPE_NOT_ALLOWED", path)]


@pytest.mark.parametrize("text", [b"MZ is a prefix", b"PK", b"BZh is not enough", b"7z", b"true"])
def test_text_that_only_looks_similar(text: bytes) -> None:
    assert _function_issues(Item(NOTES, text)) == []


@pytest.mark.parametrize("comment", [b"", b"trailing comment"])
def test_archive_appended_to_an_image(comment: bytes) -> None:
    """图片后面接着一个 zip，Python 能直接从这样的文件里导入模块。"""
    hidden = build_zip([Item("hidden.py")], end={"comment_length": len(comment)}, trailing=comment)
    content = png(8) + hidden
    path = f"{ASSETS}/logo.png"
    assert _asset_issues("logo.png", content) == [("PACKAGE_FILE_TYPE_NOT_ALLOWED", path)]
    issues = _function_issues(Item("icon.png", content))
    assert issues == [("PACKAGE_ICON_INVALID", "icon.png")]


def test_archive_inside_an_icon_chunk() -> None:
    hidden = build_zip([Item("hidden.py")])
    icon = SIGNATURE + header(8, 8) + pixels(8, 8) + chunk(b"prVt", hidden) + chunk(b"IEND")
    assert _function_issues(Item("icon.png", icon)) == [("PACKAGE_ICON_INVALID", "icon.png")]


# ---------------------------------------------------------------- 二进制文件

BINARIES = {
    "a.png": SIGNATURE,
    "a.PNG": SIGNATURE,
    "a.jpg": b"\xff\xd8\xff\xe0",
    "a.jpeg": b"\xff\xd8\xff\xe1",
    "a.gif": b"GIF89a",
    "a.webp": b"RIFF\x24\x00\x00\x00WEBPVP8 ",
    "a.pdf": b"%PDF-1.7\n",
    "a.ttf": b"\x00\x01\x00\x00\x00\x10",
    "a.otf": b"OTTO\x00\x10",
    "a.woff2": b"wOF2\x00\x01",
    "a.docx": office_file(".docx"),
    "a.xlsx": office_file(".xlsx"),
    "a.pptx": office_file(".pptx"),
}


@pytest.mark.parametrize("name", BINARIES)
def test_binary_files(name: str) -> None:
    """只能放在技能的 assets/ 下，内容和扩展名要一致。"""
    refused = "PACKAGE_FILE_TYPE_NOT_ALLOWED"
    assert _asset_issues(name, BINARIES[name]) == []
    assert _asset_issues(f"img/{name}", BINARIES[name]) == []
    assert _asset_issues(name, b"plain text") == [(refused, f"{ASSETS}/{name}")]
    for path in (f"skills/douyin-publisher/{name}", f"skills/douyin-publisher/scripts/{name}"):
        issues = package_issues(package_zip("skill", Item(path, BINARIES[name])))
        assert issues == [(refused, path)]
    path = f"src/assets/{name}"
    assert _function_issues(Item(path, BINARIES[name])) == [(refused, path)]


def test_binary_with_another_extension() -> None:
    path = f"{ASSETS}/a.png"
    for name in ("a.gif", "a.pdf", "a.docx"):
        assert _asset_issues("a.png", BINARIES[name]) == [("PACKAGE_FILE_TYPE_NOT_ALLOWED", path)]


# ---------------------------------------------------------------- 图标


@pytest.mark.parametrize("edge", [1, 512, 2048])
def test_icon(edge: int) -> None:
    icon = SIGNATURE + header(edge, edge) + pixels(edge, 1) + chunk(b"IEND")
    assert _function_issues(Item("icon.png", icon)) == []


@pytest.mark.parametrize(
    "icon",
    [
        b"",
        SIGNATURE,
        png(8, 9),
        SIGNATURE + header(0, 0) + pixels(1, 1) + chunk(b"IEND"),
        SIGNATURE + header(2049, 2049) + pixels(1, 1) + chunk(b"IEND"),
        SIGNATURE + pixels(8, 8) + header(8, 8) + chunk(b"IEND"),
        SIGNATURE + header(8, 8) + chunk(b"IEND"),
        SIGNATURE + header(8, 8) + pixels(8, 8),
        SIGNATURE + chunk(b"IHDR", b"\x00\x00\x00\x08") + pixels(8, 8) + chunk(b"IEND"),
        SIGNATURE + chunk(b"IHDR", b"", crc=1) + pixels(8, 8) + chunk(b"IEND"),
        SIGNATURE + header(8, 8) + chunk(b"IDAT", b"x", crc=1) + chunk(b"IEND"),
        png(8) + b"tail",
        png(8)[:-1],
        png(8)[:20],
        b"\xff\xd8\xff\xe0",
    ],
    ids=lambda icon: f"{len(icon)}-{icon[-6:].hex()}",
)
def test_invalid_icon(icon: bytes) -> None:
    assert _function_issues(Item("icon.png", icon)) == [("PACKAGE_ICON_INVALID", "icon.png")]


# ---------------------------------------------------------------- 一起报


def test_all_problems_are_reported_together() -> None:
    skill = "skills/douyin-publisher"
    items = [
        Item("../outside.txt"),
        Item(f"{skill}/README.md", mode=0o120777),
        Item(f"{skill}/readme.MD"),
        Item(f"{skill}/run.sh"),
        Item(f"{skill}/notes.txt", b"\xff"),
        Item(f"{skill}/SKILL.md", b"no frontmatter"),
        Item("icon.png", b"text"),
        Item("setup.py"),
        Item("src/a.py"),
    ]
    without = [f"{skill}/scripts/publish.py"]
    data = build_zip(package_items("skill", *items, without=without, license="nope", extra=1))
    assert set(package_issues(data)) == {
        ("PACKAGE_PATH_INVALID", "../outside.txt"),
        ("PACKAGE_ENTRY_TYPE_NOT_ALLOWED", f"{skill}/README.md"),
        ("PACKAGE_FILE_TYPE_NOT_ALLOWED", f"{skill}/run.sh"),
        ("PACKAGE_TEXT_NOT_UTF8", f"{skill}/notes.txt"),
        ("SKILL_INVALID", f"{skill}/SKILL.md"),
        ("PACKAGE_ICON_INVALID", "icon.png"),
        ("PACKAGE_UNEXPECTED_FILE", "setup.py"),
        ("PACKAGE_UNEXPECTED_FILE", "src"),
        ("PACKAGE_FILE_MISSING", f"{skill}/scripts/publish.py"),
        ("MANIFEST_INVALID", "manifest.json#/license"),
        ("MANIFEST_INVALID", "manifest.json#/extra"),
    }
