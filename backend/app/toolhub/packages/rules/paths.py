"""包内路径和条目类型（docs/design/store-v1.md 3.5 的「路径」「条目类型」两行）。"""

from __future__ import annotations

import re
import stat
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from .archive import ArchiveEntry
from .issues import IssueCode, IssueLog
from .limits import PATH_DEPTH_MAX, SEGMENT_MAX_BYTES
from .text import hidden_problem

_PATH_MAX_BYTES = PATH_DEPTH_MAX * (SEGMENT_MAX_BYTES + 1)
_DRIVE = re.compile(r"[A-Za-z]:")
_DOTS = frozenset({".", ".."})

# 外部属性：高 16 位是 Unix 的权限和类型，低 16 位是 Windows 的属性
_UNIX_SHIFT = 16
_DOS_MASK = 0xFFFF
_DOS_DIRECTORY = 0x10
_DOS_SPECIAL = 0x08 | 0x40 | 0x400  # 卷标、设备、重解析点（Windows 的符号链接）


def path_problem(path: str) -> str | None:
    """相对路径合不合规，目录要先去掉末尾的斜杠。清单里写的脚本路径也按它查。"""
    segments = path.split("/")
    sizes = [len(segment.encode("utf-8")) for segment in segments]
    if len(segments) > PATH_DEPTH_MAX or max(sizes) > SEGMENT_MAX_BYTES:
        return f"最多 {PATH_DEPTH_MAX} 层，每层最多 {SEGMENT_MAX_BYTES} 字节"
    if "\\" in path or any(_DRIVE.match(segment) for segment in segments):
        return "不能有反斜杠和盘符"
    if 0 in sizes or _DOTS.intersection(segments):
        return "要是相对路径，不能有空段、. 和 .."
    if not unicodedata.is_normalized("NFC", path):
        return "要用 NFC 形式的字符"
    return hidden_problem(path)


@dataclass(slots=True)
class PackageTree:
    """路径和类型都合规的条目，以及它们的全部目录（含没有单独写成条目的上级目录）。

    refused 是不合规、已经报过的条目名：别的规则要用到这个文件时，不再报「缺文件」。
    """

    files: dict[str, ArchiveEntry] = field(default_factory=dict)
    directories: set[str] = field(default_factory=set)
    refused: set[str] = field(default_factory=set)
    # 忽略大小写的路径 → (原来的写法, 是不是目录)
    _seen: dict[str, tuple[str, bool]] = field(default_factory=dict)

    def has_file(self, path: str) -> bool:
        return path in self.files or path in self.refused

    def children(self, parent: str) -> list[str]:
        """某个目录下一层的名字，parent 为空串时是根目录。"""
        prefix = f"{parent}/" if parent else ""
        return sorted(
            {
                path[len(prefix) :].partition("/")[0]
                for path in (*self.files, *self.directories)
                if path.startswith(prefix)
            }
        )

    def add(self, entry: ArchiveEntry) -> str | None:
        """记下一个条目。和前面的重名，或者既是文件又是目录时，不记，返回冲突的那段路径。"""
        path = entry.name.removesuffix("/")
        segments = path.split("/")
        parents = ["/".join(segments[:depth]) for depth in range(1, len(segments))]
        wanted = [*((parent, True) for parent in parents), (path, entry.is_dir)]
        for shown, is_dir in wanted:
            if self._seen.setdefault(shown.casefold(), (shown, is_dir)) != (shown, is_dir):
                return shown
        self.directories.update(parents)
        if entry.is_dir:
            self.directories.add(path)
        else:
            self.files[path] = entry
        return None


def build_tree(entries: Iterable[ArchiveEntry], log: IssueLog) -> PackageTree:
    tree = PackageTree()
    for entry in entries:
        problem = _entry_problem(entry) or _clash_problem(tree.add(entry))
        if problem is not None:
            tree.refused.add(entry.name)
            log.add(*problem)
    return tree


def _clash_problem(clash: str | None) -> tuple[IssueCode, str, str] | None:
    if clash is None:
        return None
    message = "忽略大小写以后和别的条目重名，或者既是文件又是目录"
    return IssueCode.PACKAGE_PATH_DUPLICATE, clash, message


def _entry_problem(entry: ArchiveEntry) -> tuple[IssueCode, str, str] | None:
    if not entry.name_valid:
        message = "文件名要用 UTF-8 编码，打包时设上 UTF-8 标志"
        return IssueCode.PACKAGE_PATH_INVALID, entry.name, message
    path = entry.name.removesuffix("/")
    problem = path_problem(path) if len(entry.name) <= _PATH_MAX_BYTES else "路径太长"
    if problem is not None:
        return IssueCode.PACKAGE_PATH_INVALID, entry.name, problem
    problem = next(_type_problems(entry), None)
    if problem is not None:
        return IssueCode.PACKAGE_ENTRY_TYPE_NOT_ALLOWED, path, problem
    return None


def _type_problems(entry: ArchiveEntry) -> Iterator[str]:
    """类型看属性和末尾的斜杠，两边要一致；没写属性的只看斜杠。"""
    kind = stat.S_IFMT(entry.attributes >> _UNIX_SHIFT)
    dos = entry.attributes & _DOS_MASK
    if kind not in (0, stat.S_IFREG, stat.S_IFDIR) or dos & _DOS_SPECIAL:
        yield "只能是普通文件和目录，不能是符号链接、设备文件"
    marked_dir = kind == stat.S_IFDIR or bool(dos & _DOS_DIRECTORY)
    marked_file = kind == stat.S_IFREG
    if (marked_dir and not entry.is_dir) or (marked_file and entry.is_dir):
        yield "属性里写的类型和文件名对不上，目录名要以 / 结尾"
    if entry.is_dir and entry.size:
        yield "目录不能有内容"
