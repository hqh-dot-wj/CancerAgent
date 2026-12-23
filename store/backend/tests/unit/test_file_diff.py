"""两个版本的文件差异（docs/design/store-v1.md 4.7）：逐行的比较，和哪些文件变了。"""

from __future__ import annotations

import itertools
import zlib

import pytest

from app.packages.compare import changed_files
from app.packages.diffs import COMPARE_MAX_LINES, CONTEXT_LINES, diff_lines, split_lines
from app.packages.schemas import DiffLineKind
from tests.support.packages import zip_bytes

pytestmark = pytest.mark.unit
type _Shown = tuple[str, int | None, int | None, str]
# 由 a、b 组成、最多 4 行的全部文本，一个字母一行
_SHORT_TEXTS = [
    "".join(letters) for size in range(5) for letters in itertools.product("ab", repeat=size)
]


def _shown(old: str, new: str) -> list[_Shown]:
    lines = diff_lines(old, new)
    assert lines is not None
    return [(line.kind.value, line.old_line, line.new_line, line.text) for line in lines]


def _numbered(count: int) -> list[str]:
    return [f"第 {number} 行\n" for number in range(1, count + 1)]


def test_change_comes_with_three_lines_on_each_side() -> None:
    old = _numbered(20)
    new = [*old[:9], "换掉\n", "多出来\n", *old[10:]]
    assert _shown("".join(old), "".join(new)) == [
        ("context", 7, 7, "第 7 行"),
        ("context", 8, 8, "第 8 行"),
        ("context", 9, 9, "第 9 行"),
        ("removed", 10, None, "第 10 行"),
        ("added", None, 10, "换掉"),
        ("added", None, 11, "多出来"),
        ("context", 11, 12, "第 11 行"),
        ("context", 12, 13, "第 12 行"),
        ("context", 13, 14, "第 13 行"),
    ]


def test_lines_between_distant_changes_are_left_out() -> None:
    old = _numbered(40)
    new = ["改\n", *old[1:39], "改\n"]
    old_lines = [line.old_line for line in diff_lines("".join(old), "".join(new)) or []]
    assert [number for number in old_lines if number is not None] == [1, 2, 3, 4, 37, 38, 39, 40]


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("", "", []),
        ("一\n", "一\n", []),
        ("", "一\n二", [("added", None, 1, "一"), ("added", None, 2, "二")]),
        ("一\n二", "", [("removed", 1, None, "一"), ("removed", 2, None, "二")]),
        # 只改了换行符、只少了最后一个换行，也是改动
        ("一\r\n", "一\n", [("removed", 1, None, "一"), ("added", None, 1, "一")]),
        ("一\n", "一", [("removed", 1, None, "一"), ("added", None, 1, "一")]),
    ],
)
def test_edges(old: str, new: str, expected: list[_Shown]) -> None:
    assert _shown(old, new) == expected


def test_lines_are_split_like_python_does() -> None:
    r"""\n、\r\n、\r 才算换行，别的分隔符留在行里，行号才对得上编辑器。"""
    assert split_lines("a\nb\r\nc\rd\x0ce f\x1cg") == ["a\n", "b\r\n", "c\r", "d\x0ce f\x1cg"]


def test_only_the_part_that_differs_counts_towards_the_limit() -> None:
    """很长的文件只改了一点，照样能比；改得太多才不比。"""
    common = "".join(_numbered(COMPARE_MAX_LINES * 3))
    half = COMPARE_MAX_LINES // 2
    old, new = "旧\n" * half, "新\n" * half
    lines = diff_lines(common + old + common, common + new + common)
    assert lines is not None
    assert len(lines) == COMPARE_MAX_LINES + 2 * CONTEXT_LINES
    assert diff_lines(common + old + common, common + new + "多一行\n" + common) is None


def test_diff_accounts_for_every_change() -> None:
    """去掉的行从旧的里拿走，多出来的行从新的里拿走，剩下的一模一样；行号都指得对。

    中间隔着没变的十行，两头换来换去，把短文本的全部组合都试一遍。
    """
    for head, tail in itertools.product(_SHORT_TEXTS, repeat=2):
        old, new = f"{head}cdefghijkl{tail}", f"{tail}cdefghijkl{head}"
        lines = diff_lines(
            "".join(f"{line}\n" for line in old), "".join(f"{line}\n" for line in new)
        )
        assert lines is not None
        for line in lines:
            assert line.old_line is None or old[line.old_line - 1] == line.text
            assert line.new_line is None or new[line.new_line - 1] == line.text
        removed = {line.old_line for line in lines if line.kind is DiffLineKind.REMOVED}
        added = {line.new_line for line in lines if line.kind is DiffLineKind.ADDED}
        kept_old = [line for number, line in enumerate(old, 1) if number not in removed]
        kept_new = [line for number, line in enumerate(new, 1) if number not in added]
        assert kept_old == kept_new


def test_same_size_and_checksum_do_not_hide_a_change() -> None:
    """大小和 CRC32 都一样、内容不一样的文件，也要列成改动。"""
    before, after = b"plumless", b"buckeroo"
    assert (len(before), zlib.crc32(before)) == (len(after), zlib.crc32(after))
    same = {"README.md": "没变\n"}
    (change,) = changed_files(
        zip_bytes({**same, "src/a.py": before}), zip_bytes({**same, "src/a.py": after})
    )
    assert (change.path, change.change.value) == ("src/a.py", "modified")
    assert (change.before_size, change.after_size) == (8, 8)
