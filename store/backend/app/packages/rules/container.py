"""按上限读压缩包（docs/design/store-v1.md 3.5 的「大小」一行），问题都用 PackageRejected 报。"""

from __future__ import annotations

from .archive import ArchiveEntry, ArchiveInvalid, TooManyEntries, parse_archive, read_entry
from .content import is_text, size_limit
from .issues import IssueCode, PackageRejected, rejected
from .limits import ENTRIES_MAX, PACKAGE_MAX_BYTES, RATIO_MAX, UNPACKED_MAX_BYTES, shown_size
from .model import PackageFile


class PackageArchive:
    """解析好的压缩包。整个包的问题在解析时就抛，path 为空串。"""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.entries = _entries(data)

    def find(self, path: str) -> ArchiveEntry | None:
        """按路径找文件，目录不算。"""
        found = (entry for entry in self.entries if entry.name == path and not entry.is_dir)
        return next(found, None)

    def files(self) -> tuple[PackageFile, ...]:
        """全部文件，按路径排序。"""
        files = (
            PackageFile(entry.name, entry.size, is_text(entry.name))
            for entry in self.entries
            if not entry.is_dir
        )
        return tuple(sorted(files, key=lambda file: file.path))

    def content(self, entry: ArchiveEntry) -> bytes:
        """解开一个条目并核对校验和，大小要先用 size_problem 查过。"""
        try:
            return read_entry(self.data, entry)
        except ArchiveInvalid as exc:
            raise rejected(IssueCode.PACKAGE_ARCHIVE_INVALID, "", str(exc)) from exc

    def bounded(self, entry: ArchiveEntry) -> bytes:
        """先查大小再解开。"""
        problem = size_problem(entry)
        if problem is not None:
            raise _too_large(entry.name, problem)
        return self.content(entry)


def size_problem(entry: ArchiveEntry) -> str | None:
    limit = size_limit(entry.name)
    if entry.size > limit:
        return f"最多 {shown_size(limit)}"
    return f"压缩比超过 {RATIO_MAX}" if entry.size > RATIO_MAX * entry.packed else None


def _entries(data: bytes) -> tuple[ArchiveEntry, ...]:
    if len(data) > PACKAGE_MAX_BYTES:
        raise _too_large("", f"包最多 {shown_size(PACKAGE_MAX_BYTES)}")
    try:
        entries = parse_archive(data, entries_max=ENTRIES_MAX)
    except TooManyEntries as exc:
        raise _too_large("", f"最多 {ENTRIES_MAX} 个条目") from exc
    except ArchiveInvalid as exc:
        raise rejected(IssueCode.PACKAGE_ARCHIVE_INVALID, "", str(exc)) from exc
    if sum(entry.size for entry in entries) > UNPACKED_MAX_BYTES:
        raise _too_large("", f"解开后合计最多 {shown_size(UNPACKED_MAX_BYTES)}")
    return entries


def _too_large(path: str, message: str) -> PackageRejected:
    return rejected(IssueCode.PACKAGE_TOO_LARGE, path, message)
