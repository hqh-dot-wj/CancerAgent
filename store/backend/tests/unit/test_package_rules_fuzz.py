"""固定种子的模糊测试：对任意输入，要么返回结果，要么抛 PackageRejected，不抛别的异常。"""

from __future__ import annotations

import io
import json
import struct
import zipfile
from collections.abc import Callable
from typing import Any

import pytest

from app.packages import rules
from tests.support.package_rules import (
    Dice,
    Item,
    build_zip,
    find_case,
    mutate,
    mutate_value,
    package_items,
    package_zip,
    splice,
)
from tests.support.rule_images import png
from tests.support.rule_office import (
    MAIN_PARTS,
    content_types,
    office_file,
    relationship,
    relationships,
)

pytestmark = [pytest.mark.unit, pytest.mark.security]

SKILL = "skills/douyin-publisher"
EXTRA = {
    "function": [Item("icon.png", png(8)), Item("README.md", "# 说明\n".encode())],
    "skill": [
        Item("LICENSE", b"MIT"),
        Item(f"{SKILL}/assets/a.docx", office_file(".docx")),
        Item(f"{SKILL}/assets/a.png", png(8)),
    ],
}
READERS: tuple[Callable[[bytes], Any], ...] = (
    rules.inspect_package,
    rules.read_identity,
    rules.list_package_files,
    rules.read_package_files,
    lambda data: rules.read_package_file(data, "manifest.json"),
)
YAML_FRAGMENTS = (
    *("&a ", "*a", "<<: ", "!!int ", "!!timestamp x", "? ", ": ", "- ", "[", "]", "{", "}", ","),
    *("|", ">", "'", '"', "\t", "%", "---\n", "...\n", "#", "@", "`", "\n", "\r", "\\x", "\\0"),
    *("0x_", "0b_", "1:1.5", "2024-99-99", "1e999", ".inf", "~", "yes", "=", "\u2028", "\x85"),
    *("\x00", "\ufeff", "\u200b", '"\\ud800"', "name: demo\n", "metadata: {a: b}\n"),
)
JSON_FRAGMENTS = (
    *("{", "}", "[", "]", ",", ":", '"', "\\", "null", "true", "-", "1e999", "NaN", "-Infinity"),
    *('"\\ud800"', "\\u0000", "\x00", "\ufeff", "9" * 5000, "[" * 40, '"type": 1,', " " * 70_000),
)


XML_FRAGMENTS = (
    *(
        "<",
        ">",
        "/",
        "<a>",
        "</a>",
        "<a",
        "<!--",
        "-->",
        "<![CDATA[",
        "]]>",
        "<?x y?>",
        '"',
        "=",
        ":",
    ),
    *("&", "&amp;", "&#0;", "&#xD800;", "&#x110000;", "&b;", "<!DOCTYPE a>", "<!ENTITY b 'c'>"),
    *("\x00", "\x01", "\ufeff", "\uffff", "\U0001f600", " xmlns:a=''", " xmlns='x'", " Type='x'"),
    *(" TargetMode='External'", "https:", "UTF-7", "1.1", " " * 70_000),
)


def _accepts(read: Callable[[bytes], Any], data: bytes) -> bool:
    try:
        read(data)
    except rules.PackageRejected as exc:
        assert 0 < len(exc.issues) <= rules.ISSUES_MAX
        assert all(issue.message and len(issue.message) <= 500 for issue in exc.issues)
        assert all(len(issue.path) <= 1000 for issue in exc.issues)
        return False
    return True


def _read_by_zipfile(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        files = [info for info in archive.infolist() if not info.is_dir()]
        return {info.filename: archive.read(info) for info in files}


def _accepted_like_zipfile(data: bytes) -> bool:
    """运行器用 zipfile 解包：规则收下的，它要读得出一样的内容，不然装上了也跑不了。"""
    accepted = _accepts(rules.inspect_package, data)
    assert not accepted or _read_by_zipfile(data) == rules.read_package_files(data)
    return accepted


@pytest.mark.parametrize("kind", ["function", "skill"])
def test_damaged_packages(kind: str) -> None:
    """随机改字节、截断：几乎都要被拒绝，只有改到时间这类不影响内容的字段时才可能通过。"""
    data = package_zip(kind, *EXTRA[kind])
    assert all(_accepts(read, data) for read in READERS)
    dice = Dice(f"damaged-{kind}")
    damaged = [mutate(data, dice) for _ in range(400)]
    for changed in damaged:
        for read in READERS:
            _accepts(read, changed)
    assert sum(_accepted_like_zipfile(changed) for changed in damaged) < 40


def test_every_header_byte() -> None:
    """第一个本地文件头、中央目录、结束记录，每个字节各改几种值。"""
    data = package_zip("function", Item("src/数据.txt", b"text", mode=0o100644))
    (directory,) = struct.unpack_from("<I", data, len(data) - 6)
    accepted = 0
    for offset in (*range(44), *range(directory, len(data))):
        for value in {0, 64, 255, data[offset] ^ 1, data[offset] ^ 8} - {data[offset]}:
            changed = data[:offset] + bytes([value]) + data[offset + 1 :]
            accepted += _accepted_like_zipfile(changed)
    assert accepted > 100


@pytest.mark.parametrize("kind", ["function", "skill"])
def test_damaged_contents(kind: str) -> None:
    """改完内容再重新打包，压缩包本身是好的，查的是里面的文件。"""
    items = package_items(kind, *EXTRA[kind])
    dice = Dice(f"contents-{kind}")
    for _ in range(300):
        index = dice.below(len(items))
        content = mutate(items[index].content or b"x", dice)
        changed = [*items[:index], Item(items[index].name, content), *items[index + 1 :]]
        _accepts(rules.inspect_package, build_zip(changed))


@pytest.mark.parametrize("kind", ["function-l0", "skill-l2"])
def test_odd_manifests(kind: str) -> None:
    """合法的 JSON，随便一处换成奇怪的值。"""
    manifest = find_case("manifests", kind)["manifest"]
    dice = Dice(f"manifest-{kind}")
    codes = set()
    for _ in range(400):
        changed = mutate_value(manifest, dice)
        if dice.below(2):
            changed = mutate_value(changed, dice)
        raw = json.dumps(changed).encode()
        facts, issues = rules.inspect_manifest(raw)
        assert (facts is None) == bool(issues)
        codes |= {issue.code for issue in issues}
        _accepts(
            rules.inspect_package, package_zip(kind.partition("-")[0], Item("manifest.json", raw))
        )
    assert rules.IssueCode.MANIFEST_INVALID in codes


def test_broken_json() -> None:
    text = json.dumps(find_case("manifests", "skill-l2")["manifest"], ensure_ascii=False)
    dice = Dice("json")
    for _ in range(600):
        facts, issues = rules.inspect_manifest(splice(text, JSON_FRAGMENTS, dice).encode())
        assert (facts is None) == bool(issues)


def test_broken_skill_md() -> None:
    text = find_case("skills", "all-keys")["content"]
    dice = Dice("skill")
    allowed = {rules.IssueCode.SKILL_INVALID, rules.IssueCode.PACKAGE_TEXT_NOT_UTF8}
    for _ in range(800):
        changed = splice(text, YAML_FRAGMENTS, dice)
        if dice.below(2):
            changed = splice(changed, YAML_FRAGMENTS, dice)
        document, issues = rules.inspect_skill_md(
            changed.encode(), directory="douyin-publisher", path=f"{SKILL}/SKILL.md"
        )
        assert (document is None) == bool(issues)
        assert {issue.code for issue in issues} <= allowed


def test_broken_office_xml() -> None:
    """改的是 docx 里要解析的两份 XML，外面的压缩包都是好的。"""
    settings = "word/_rels/settings.xml.rels"
    texts = {
        "[Content_Types].xml": content_types({"word/document.xml": MAIN_PARTS[".docx"][1]}),
        settings: relationships(relationship("hyperlink", "https://docs.test/", "External")),
    }
    dice = Dice("office")
    for _ in range(300):
        name = dice.pick(list(texts))
        changed = splice(texts[name].decode(), XML_FRAGMENTS, dice).encode()
        if dice.below(2):
            changed = mutate(changed, dice)
        document = Item(f"{SKILL}/assets/a.docx", office_file(".docx", files={name: changed}))
        _accepts(rules.inspect_package, package_zip("skill", document))
