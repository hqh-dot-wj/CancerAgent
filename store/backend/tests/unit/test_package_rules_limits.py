"""大小、条目数、压缩比和路径的上限：刚好等于能收，多一就不收（docs/design/store-v1.md 3.5）。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from app.packages.rules import limits
from tests.support.package_rules import STORED, Item, build_zip, deflate, package_items, package_zip
from tests.support.rule_images import png
from tests.support.rule_issues import package_issues

pytestmark = pytest.mark.unit

DATA = "src/text_tools/data.txt"
SKILL = "skills/douyin-publisher"
WHOLE = [("PACKAGE_TOO_LARGE", "")]


def _text(size: int) -> bytes:
    """能压缩、但压缩比到不了上限的文字。"""
    head = hashlib.shake_256(b"text").hexdigest(size // 80).encode()
    return head + b"a" * (size - len(head))


def _stored(path: str, size: int) -> Item:
    return Item(path, b"a" * size, method=STORED)


@pytest.mark.parametrize("over", [0, 1])
def test_package_size(over: int) -> None:
    overhead = len(package_zip("function", _stored(DATA, 0)))
    data = package_zip("function", _stored(DATA, limits.PACKAGE_MAX_BYTES - overhead + over))
    assert len(data) == limits.PACKAGE_MAX_BYTES + over
    assert package_issues(data) == (WHOLE if over else [])


@pytest.mark.parametrize("over", [0, 1])
def test_unpacked_size(over: int) -> None:
    base = package_items("function")
    rest = limits.UNPACKED_MAX_BYTES - sum(len(item.content) for item in base) + over
    sizes = [rest // 5] * 4 + [rest - rest // 5 * 4]
    files = [Item(f"src/text_tools/{index}.txt", _text(size)) for index, size in enumerate(sizes)]
    assert package_issues(build_zip([*base, *files])) == (WHOLE if over else [])


@pytest.mark.parametrize("over", [0, 1])
def test_file_size(over: int) -> None:
    data = package_zip("function", Item(DATA, _text(limits.FILE_MAX_BYTES + over)))
    assert package_issues(data) == ([("PACKAGE_TOO_LARGE", DATA)] if over else [])


@pytest.mark.parametrize("over", [0, 1])
def test_entry_count(over: int) -> None:
    """目录也算条目。"""
    base = [Item("src/"), *package_items("function")]
    count = limits.ENTRIES_MAX - len(base) + over
    files = [Item(f"src/text_tools/n{index}.txt") for index in range(count)]
    assert package_issues(build_zip([*base, *files])) == (WHOLE if over else [])


@pytest.mark.parametrize("over", [0, 1])
def test_compression_ratio(over: int) -> None:
    head = _text(4000)
    size = 0
    for _ in range(8):  # 尾巴的长短几乎不影响压缩后的大小，几轮就稳定
        size = limits.RATIO_MAX * len(deflate(head + b"b" * max(size - len(head), 0)))
    content = head + b"b" * (size - len(head) + over)
    assert len(deflate(content)) * limits.RATIO_MAX + over == len(content)
    issues = package_issues(package_zip("function", Item(DATA, content)))
    assert issues == ([("PACKAGE_TOO_LARGE", DATA)] if over else [])


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        ("README.md", limits.README_MAX_BYTES),
        (f"{SKILL}/references/SKILL.md", limits.FILE_MAX_BYTES // 2),
    ],
)
def test_text_files_with_their_own_limit(path: str, limit: int) -> None:
    """只有技能目录里的那个 SKILL.md 另有上限，更深的同名文件按普通文件算。"""
    assert package_issues(package_zip("skill", _stored(path, limit))) == []


def test_readme_too_large() -> None:
    data = package_zip("skill", _stored("README.md", limits.README_MAX_BYTES + 1))
    assert package_issues(data) == [("PACKAGE_TOO_LARGE", "README.md")]


@pytest.mark.parametrize("over", [0, 1])
def test_manifest_size(over: int) -> None:
    raw = package_items("function")[0].content
    padded = raw + b" " * (limits.MANIFEST_MAX_BYTES - len(raw) + over)
    issues = package_issues(package_zip("function", Item("manifest.json", padded, method=STORED)))
    assert issues == ([("PACKAGE_TOO_LARGE", "manifest.json")] if over else [])


@pytest.mark.parametrize("over", [0, 1])
def test_skill_md_size(over: int) -> None:
    head = "---\nname: douyin-publisher\ndescription: 发布作品\n---\n".encode()
    content = head + b"a" * (limits.SKILL_MD_MAX_BYTES - len(head) + over)
    path = f"{SKILL}/SKILL.md"
    issues = package_issues(package_zip("skill", Item(path, content, method=STORED)))
    assert issues == ([("PACKAGE_TOO_LARGE", path)] if over else [])


@pytest.mark.parametrize("over", [0, 1])
def test_icon_size(over: int) -> None:
    icon = png(8, size=limits.ICON_MAX_BYTES + over)
    assert len(icon) == limits.ICON_MAX_BYTES + over
    issues = package_issues(package_zip("function", Item("icon.png", icon, method=STORED)))
    assert issues == ([("PACKAGE_TOO_LARGE", "icon.png")] if over else [])


@pytest.mark.parametrize(
    ("path", "ok"),
    [
        ("src/2/3/4/5/6/7/8.py", True),
        ("src/2/3/4/5/6/7/8/9.py", False),
        (f"src/{'a' * 97}.py", True),
        (f"src/{'a' * 98}.py", False),
        (f"src/{'字' * 32}a.py", True),  # 按 UTF-8 的字节数算
        (f"src/{'字' * 33}.py", False),
        (f"src/{'a' * 100}/x.py", True),
        (f"src/{'a' * 101}/x.py", False),
        (f"src/{'a' * 60_000}.py", False),
    ],
    ids=lambda value: str(value)[:40],
)
def test_path_depth_and_length(path: str, ok: bool) -> None:
    issues = package_issues(package_zip("function", Item(path)))
    assert [code for code, _ in issues] == ([] if ok else ["PACKAGE_PATH_INVALID"])


def test_directories_count_towards_depth() -> None:
    assert package_issues(package_zip("function", Item("src/2/3/4/5/6/7/8/"))) == []
    deep = "src/2/3/4/5/6/7/8/9/"
    issues = package_issues(package_zip("function", Item(deep)))
    assert issues == [("PACKAGE_PATH_INVALID", deep)]


def test_too_large_file_does_not_hide_other_problems() -> None:
    manifest: dict[str, Any] = {"license": "not a license"}
    big = Item(DATA, _text(limits.FILE_MAX_BYTES + 1))
    issues = package_issues(package_zip("function", big, **manifest))
    assert set(issues) == {
        ("MANIFEST_INVALID", "manifest.json#/license"),
        ("PACKAGE_TOO_LARGE", DATA),
    }


@pytest.mark.parametrize("count", [99, 100, 101, 300])
def test_at_most_one_hundred_issues(count: int) -> None:
    operations = json.loads(package_items("function")[0].content)["operations"]
    unknown = {f"field{index}": 1 for index in range(count)}
    issues = package_issues(package_zip("function", operations=operations, **unknown))
    assert len(issues) == min(count, 100)


def test_hundred_issues_across_files() -> None:
    """清单只有一处问题，其余的来自文件。"""
    bad = [Item(f"src/text_tools/n{index}.exe") for index in range(150)]
    issues = package_issues(package_zip("function", *bad, license="nope"))
    assert len(issues) == 100
    assert issues[0] == ("MANIFEST_INVALID", "manifest.json#/license")
