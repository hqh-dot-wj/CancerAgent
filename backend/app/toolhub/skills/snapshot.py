"""工作区快照（tar.gz）的读写（docs/design/store-v1.md 8.2、8.4、10.1）。

和 executor 的 runner/snapshot.py 同一种格式、同样的上限：一边打的，另一边解得开。平台这边在内存里
处理，不落盘。快照里的内容是沙箱里的代码写的，不可信：

- 只认普通文件和目录，先查路径再收，边解边数；有一处不合规，整份都不用；
- 整个 gzip 流要读得完（校验和在末尾），归档后面不能有多余的数据：tarfile 遇到坏的条目头会当作归档
  结束，后面的条目就悄悄丢了；
- 每收下一个条目才多给一份读取的额度，没用完的不累加：扩展头在交出条目之前就读进内存了，只限总量的
  话，很小的快照也能解出几千万条扩展头，或者套几千层长文件名；
- 文件和目录都不能重名：个数的上限按不同的路径数，重名的目录放过去，条目就没有上限；
- 只留要用的内容：核对一份快照、取一个文件时，不用把 64 MiB 都放进内存。收过的条目也不让 tarfile
  留着。

打包时路径排序，时间、属主、权限位都是固定值：内容一样，字节就一样。解压、打包是 CPU 活，调用方放到
线程里做。不合规抛 SnapshotInvalidError，超过上限抛 WorkspaceTooLargeError。
"""

from __future__ import annotations

import gzip
import io
import tarfile
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import IO

from app.toolhub.skills.errors import (
    SkillArgumentsError,
    SnapshotInvalidError,
    WorkspaceTooLargeError,
)
from app.toolhub.skills.paths import TMP_NAME, in_tmp, parent_dirs, path_problem

__all__ = [
    "SNAPSHOT_MAX_BYTES",
    "WORKSPACE_MAX_BYTES",
    "WORKSPACE_MAX_DIRS",
    "WORKSPACE_MAX_FILES",
    "Snapshot",
    "Workspace",
    "check_usage",
    "count_files",
    "pack",
    "read_files",
    "unpack",
]

_MIB = 1024 * 1024
SNAPSHOT_MAX_BYTES = 16 * _MIB
WORKSPACE_MAX_BYTES = 64 * _MIB
WORKSPACE_MAX_FILES = 1000
WORKSPACE_MAX_DIRS = 1000
_READ_CHUNK = 64 * 1024
_FILE_MODE = 0o644
_DIR_MODE = 0o755
_COMPRESS_LEVEL = 6
# 一个条目在 tar 里除内容以外最多占多少：头、长路径的扩展头、补齐
_ENTRY_OVERHEAD_BYTES = 4 * 1024
# 除了条目的内容，还能接着读多少：下一个条目的头，tarfile 一次多读的一块，归档末尾补齐的空块
_NEXT_ENTRY_BYTES = _ENTRY_OVERHEAD_BYTES + 2 * tarfile.RECORDSIZE
_UNREADABLE = (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError, ValueError)

type _Wanted = Callable[[str], bool]


def _invalid(message: str) -> SnapshotInvalidError:
    return SnapshotInvalidError(f"工作区的快照不合规：{message}")


def _within(count: int, limit: int, message: str) -> None:
    if count > limit:
        raise WorkspaceTooLargeError(f"工作区超出上限：{message}")


@dataclass(frozen=True, slots=True)
class Snapshot:
    """整份查过、可以存下来的快照。"""

    data: bytes = field(repr=False)
    file_count: int


@dataclass(slots=True)
class Workspace:
    """工作区里的全部内容，路径都相对 /workspace。"""

    files: dict[str, bytes] = field(default_factory=dict)
    dirs: set[str] = field(default_factory=set)

    def write(self, path: str, content: bytes) -> None:
        """写一个文件，同名的覆盖；path 先用 paths.write_problem 查过。"""
        parents = parent_dirs(path)
        if path in self.dirs:
            raise SkillArgumentsError(f"工作区里的 {path!r} 是目录")
        if any(parent in self.files for parent in parents):
            raise SkillArgumentsError(f"{path!r} 的上级目录在工作区里是文件")
        self.dirs.update(parents)
        self.files[path] = content

    def without_tmp(self) -> Workspace:
        """临时目录里的只给这一次的脚本用，不留下来。"""
        files = {path: content for path, content in self.files.items() if not in_tmp(path)}
        return Workspace(files, {path for path in self.dirs if not in_tmp(path)})

    def snapshot(self) -> Snapshot:
        return Snapshot(pack(self), len(self.files))


class _Usage:
    """数到的文件、目录和字节，超过上限就抛 WorkspaceTooLargeError。"""

    def __init__(self) -> None:
        self._files = 0
        self._dirs = 0
        self._size = 0

    def add_file(self, size: int) -> None:
        self._files += 1
        self._size += size
        _within(self._files, WORKSPACE_MAX_FILES, f"文件超过 {WORKSPACE_MAX_FILES} 个")
        limit = f"文件合计超过 {WORKSPACE_MAX_BYTES // _MIB} MiB"
        _within(self._size, WORKSPACE_MAX_BYTES, limit)

    def add_dir(self) -> None:
        self._dirs += 1
        _within(self._dirs, WORKSPACE_MAX_DIRS, f"目录超过 {WORKSPACE_MAX_DIRS} 个")


# ---------------------------------------------------------------- 解包


class _Metered(io.RawIOBase):
    """解压出来的流：读多少按收下的条目给额度；记下最后一个非零字节的位置，核对归档的末尾用。"""

    def __init__(self, source: gzip.GzipFile) -> None:
        super().__init__()
        self._source = source
        self._count = 0
        self._allowed = _NEXT_ENTRY_BYTES
        self.data_end = 0

    def readable(self) -> bool:
        return True

    def allow(self, size: int) -> None:
        """收下了一个条目：可以接着读它的内容，和下一个条目的头。从现在读到的位置算起。"""
        self._allowed = self._count + size + _NEXT_ENTRY_BYTES

    def read(self, size: int = -1) -> bytes:
        chunk = self._source.read(size)
        kept = len(chunk.rstrip(b"\0"))
        if kept:
            self.data_end = self._count + kept
        self._count += len(chunk)
        if self._count > self._allowed:
            raise _invalid("条目的头太长，或者归档的末尾有多余的数据")
        return chunk


@dataclass(slots=True)
class _Found:
    """快照里有什么：sizes 是全部文件，contents 只有要的。"""

    sizes: dict[str, int] = field(default_factory=dict)
    contents: dict[str, bytes] = field(default_factory=dict)
    dirs: set[str] = field(default_factory=set)


class _Unpacker:
    """逐个收 tar 里的条目，内容只留 wanted 选中的。"""

    def __init__(self, stream: _Metered, wanted: _Wanted) -> None:
        self._stream = stream
        self._wanted = wanted
        self._usage = _Usage()
        self.found = _Found()

    def add(self, archive: tarfile.TarFile, member: tarfile.TarInfo) -> None:
        problem = path_problem(member.name)
        if problem is not None:
            raise _invalid(f"有一条路径{problem}")
        if member.isdir():
            if member.name in self.found.dirs:  # 两边打包都按路径排序，目录总在它的内容前面
                raise _invalid("有重名的目录")
            self._add_dirs([*parent_dirs(member.name), member.name])
            self._stream.allow(0)
        elif member.isreg() and not member.issparse() and member.size >= 0:
            self._add_dirs(parent_dirs(member.name))
            self._add_file(archive, member)
        else:
            raise _invalid("有不是普通文件和目录的条目")

    def _add_dirs(self, paths: Iterable[str]) -> None:
        for path in paths:
            if path in self.found.dirs:
                continue
            if path in self.found.sizes:
                raise _invalid("有一条路径既是文件又是目录")
            self._usage.add_dir()
            self.found.dirs.add(path)

    def _add_file(self, archive: tarfile.TarFile, member: tarfile.TarInfo) -> None:
        path, found = member.name, self.found
        if path in found.sizes or path in found.dirs or path == TMP_NAME:
            raise _invalid("有重名的文件")
        self._usage.add_file(member.size)
        self._stream.allow(member.size)
        source = archive.extractfile(member)
        if source is None:
            raise _invalid("有读不出来的文件")
        with source:
            size = self._copy(path, source)
        if size != member.size:
            raise _invalid("有内容不完整的文件")
        found.sizes[path] = size

    def _copy(self, path: str, source: IO[bytes]) -> int:
        """读完一个文件，返回大小；不要的也要读完，后面的条目才读得到。"""
        if self._wanted(path):
            content = source.read()
            self.found.contents[path] = content
            return len(content)
        size = 0
        while chunk := source.read(_READ_CHUNK):
            size += len(chunk)
        return size


def _read_archive(stream: _Metered, wanted: _Wanted) -> _Found:
    unpacker = _Unpacker(stream, wanted)
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        archive.stream = True  # 读过的条目默认都留在 archive.members 里，连同扩展头
        for member in archive:
            unpacker.add(archive, member)
        end = archive.offset
    while stream.read(_READ_CHUNK):  # 读到 gzip 流的末尾，它的校验和才查得到
        continue
    if stream.data_end > end:
        raise _invalid("归档的末尾有多余的数据")
    return unpacker.found


def _opened(data: bytes, wanted: _Wanted) -> _Found:
    """整份查一遍，留下 wanted 选中的内容；空的快照就是空的工作区。"""
    if not data:
        return _Found()
    _within(len(data), SNAPSHOT_MAX_BYTES, f"快照超过 {SNAPSHOT_MAX_BYTES // _MIB} MiB")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as plain:
            return _read_archive(_Metered(plain), wanted)
    except _UNREADABLE as exc:
        raise _invalid(f"读不出来（{type(exc).__name__}）") from None


def unpack(data: bytes) -> Workspace:
    """解出全部内容。"""
    found = _opened(data, lambda _path: True)
    return Workspace(found.contents, found.dirs)


def count_files(data: bytes) -> int:
    """整份查一遍，只给文件数。"""
    return len(_opened(data, lambda _path: False).sizes)


def read_files(data: bytes, wanted: _Wanted) -> dict[str, bytes]:
    """整份查一遍，只留 wanted 选中的文件的内容。"""
    return _opened(data, wanted).contents


# ---------------------------------------------------------------- 打包


def _member(path: str, content: bytes | None) -> tarfile.TarInfo:
    """content 为空的是目录。TarInfo 的属主和时间默认就是 0。"""
    member = tarfile.TarInfo(path)
    member.type = tarfile.DIRTYPE if content is None else tarfile.REGTYPE
    member.mode = _DIR_MODE if content is None else _FILE_MODE
    member.size = 0 if content is None else len(content)
    return member


def check_usage(sizes: Iterable[int], dirs: int = 0) -> None:
    """这么多、这么大的文件和 dirs 个目录，工作区放不放得下。"""
    usage = _Usage()
    for size in sizes:
        usage.add_file(size)
    for _ in range(dirs):
        usage.add_dir()


def pack(workspace: Workspace) -> bytes:
    """打成 tar.gz。"""
    check_usage(map(len, workspace.files.values()), len(workspace.dirs))
    sink = io.BytesIO()
    with (
        gzip.GzipFile("", "wb", _COMPRESS_LEVEL, fileobj=sink, mtime=0) as packed,
        tarfile.open(fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as archive,
    ):
        for path in sorted([*workspace.files, *workspace.dirs]):
            content = workspace.files.get(path)
            source = None if content is None else io.BytesIO(content)
            archive.addfile(_member(path, content), source)
    data = sink.getvalue()
    _within(len(data), SNAPSHOT_MAX_BYTES, f"快照压缩后超过 {SNAPSHOT_MAX_BYTES // _MIB} MiB")
    return data
