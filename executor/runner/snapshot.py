"""工作区快照：解到 /workspace，执行后比出变化，再打成 tar.gz（docs/design/store-v1.md 8.2、8.4）。

- 只收普通文件和目录；链接、设备、管道打包时跳过，解包时出现就算不合规。不收 /workspace/tmp；
- 解包边解边数，不恢复属主、时间和权限位；整个 gzip 流要读得完，归档末尾不能有多余的数据；
- 每收下一个条目才多给一份读取的额度：扩展头（长路径、注释）在交出条目之前就整个读进内存，
  只限总量的话，很小的快照也能让一个扩展头解出几十 MiB，或者把长文件名套上几千层；
- 文件和目录都不能重名：个数的上限按不同的路径数，重名的目录放过去，条目就没有上限；
- 打包时路径排序，时间、属主、权限位都固定：内容一样，字节就一样；
- 上限（文件合计、文件数、目录数、压缩后的大小）解包、打包用同一套，打得出来的下一次就解得开。
解包时脚本还没跑，发来的快照不合规、超过上限、放不下，都抛 BundleError(PACKAGE_INVALID)；
BundleError(WORKSPACE_TOO_LARGE) 只用于脚本跑完以后的工作区超过上限。
"""

from __future__ import annotations

import errno
import gzip
import hashlib
import io
import os
import stat
import tarfile
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import IO, Protocol

from runner.bundle import BundleError, parent_dirs, shown, workspace_path_problem
from runner.channel import SetupError
from runner.protocol import (
    OUTPUT_INVALID,
    PACKAGE_INVALID,
    SNAPSHOT_MAX_BYTES,
    WORKSPACE_MAX_BYTES,
    WORKSPACE_MAX_DIRS,
    WORKSPACE_MAX_FILES,
    WORKSPACE_TOO_LARGE,
    ChangeInfo,
)

TMP_NAME = "tmp"  # /workspace/tmp 是 TMPDIR，不进快照
COPY_CHUNK = 64 * 1024
FILE_MODE = 0o644  # 快照里固定的权限位
DIR_MODE = 0o755
OWNER_READ = 0o400
OWNER_ALL = 0o700
COMPRESS_LEVEL = 6
# tar 流里文件内容以外的部分：每个条目的头、长路径的扩展头和补齐，末尾的空块
ENTRY_OVERHEAD_BYTES = 4 * 1024
# 收下一个条目以后，除了它的内容还能读多少：下一个条目的头，tarfile 一次多读的一块，
# 归档末尾补齐的空块
NEXT_ENTRY_BYTES = ENTRY_OVERHEAD_BYTES + 2 * tarfile.RECORDSIZE
TAR_MAX_BYTES = (
    WORKSPACE_MAX_BYTES
    + (WORKSPACE_MAX_FILES + WORKSPACE_MAX_DIRS) * ENTRY_OVERHEAD_BYTES
    + tarfile.RECORDSIZE
)
# 写不进 /workspace，原因在快照自己：内容放不下，或者有一段名字比文件系统允许的长
UNFIT_ERRNOS = {
    errno.ENOSPC: "工作区放不下",
    errno.EDQUOT: "工作区放不下",
    errno.EFBIG: "工作区放不下",
    errno.ENAMETOOLONG: "有一段路径太长",
}
BAD_SNAPSHOT = (
    tarfile.TarError,
    gzip.BadGzipFile,
    zlib.error,
    EOFError,
    ValueError,
    RecursionError,
)
# 不跟随链接；O_BINARY 只有 Windows 上的单元测试用得到
OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)


@dataclass(frozen=True, slots=True)
class FileState:
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class Tree:
    """工作区里的内容，路径都相对 /workspace，不含 tmp。"""

    files: dict[str, FileState] = field(default_factory=dict)
    dirs: frozenset[str] = frozenset()


def _invalid(message: str) -> BundleError:
    return BundleError(PACKAGE_INVALID, f"工作区快照不合规：{message}")


def _too_large(message: str) -> BundleError:
    return BundleError(WORKSPACE_TOO_LARGE, f"工作区超出上限：{message}")


def _in_tmp(path: str) -> bool:
    return path.split("/", 1)[0] == TMP_NAME


class _Usage:
    """数到的文件、目录和字节。超过上限就抛 refuse 造的异常：解包和执行后用的错误码不一样。"""

    def __init__(self, refuse: Callable[[str], BundleError]) -> None:
        self._refuse = refuse
        self.files = 0
        self.dirs = 0
        self.size = 0

    def add_file(self, size: int) -> None:
        self.files += 1
        self.size += size
        if self.files > WORKSPACE_MAX_FILES:
            raise self._refuse(f"文件超过 {WORKSPACE_MAX_FILES} 个")
        if self.size > WORKSPACE_MAX_BYTES:
            raise self._refuse(f"文件合计超过 {WORKSPACE_MAX_BYTES} 字节")

    def add_dir(self) -> None:
        self.dirs += 1
        if self.dirs > WORKSPACE_MAX_DIRS:
            raise self._refuse(f"目录超过 {WORKSPACE_MAX_DIRS} 个")


def _copy(source: IO[bytes], sink: IO[bytes] | None = None) -> FileState:
    """读完 source，算出大小和 sha256；给了 sink 就同时写进去。"""
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(COPY_CHUNK):
        digest.update(chunk)
        size += len(chunk)
        if sink is not None:
            sink.write(chunk)
    return FileState(size=size, sha256=digest.hexdigest())


# ---------------------------------------------------------------- 解包


class _Readable(Protocol):
    def read(self, size: int, /) -> bytes: ...


class _Metered(io.RawIOBase):
    """给解压出来的流计数：总量有上限，读多少也按收下的条目给额度，超过就停。

    另记下最后一个非零字节的位置，核对归档的末尾用。
    """

    def __init__(self, source: _Readable) -> None:
        super().__init__()
        self._source = source
        self._count = 0
        self._allowed = NEXT_ENTRY_BYTES
        self.data_end = 0

    def readable(self) -> bool:
        return True

    def allow(self, size: int) -> None:
        """收下了一个条目：接着可以读它的 size 字节内容，和下一个条目的头。

        从现在读到的位置算起，前面没用完的不累加。
        """
        self._allowed = self._count + size + NEXT_ENTRY_BYTES

    def read(self, size: int = -1) -> bytes:
        chunk = self._source.read(size)
        kept = len(chunk.rstrip(b"\0"))
        if kept:
            self.data_end = self._count + kept
        self._count += len(chunk)
        if self._count > TAR_MAX_BYTES:
            raise _invalid(f"解开后超过 {TAR_MAX_BYTES} 字节")
        if self._count > self._allowed:
            raise _invalid("有条目的头太长，或者归档的末尾有多余的数据")
        return chunk


class _Unpacker:
    """把 tar 里的条目写到 root 下。路径都查过，也从不建链接，写不到外面去。"""

    def __init__(self, root: str, stream: _Metered) -> None:
        self._root = root
        self._stream = stream
        self._usage = _Usage(_invalid)
        self._files: dict[str, FileState] = {}
        self._dirs: set[str] = set()

    def tree(self) -> Tree:
        """解出来的内容。tmp 下的照样解出来给脚本用，但不算进快照。"""
        files = {path: state for path, state in self._files.items() if not _in_tmp(path)}
        return Tree(files=files, dirs=frozenset(p for p in self._dirs if not _in_tmp(p)))

    def add(self, archive: tarfile.TarFile, member: tarfile.TarInfo) -> None:
        problem = workspace_path_problem(member.name)
        if problem is not None:
            raise _invalid(f"路径{problem}：{shown(member.name)}")
        if member.isdir():
            if member.name in self._dirs:  # 打包时按路径排序，目录总在它的内容前面
                raise _invalid(f"{shown(member.name)} 重名")
            self._add_dirs([*parent_dirs(member.name), member.name])
            self._stream.allow(0)
        elif member.isreg() and not member.issparse() and member.size >= 0:
            self._add_dirs(parent_dirs(member.name))
            self._add_file(archive, member)
        else:
            raise _invalid(f"{shown(member.name)} 不是普通文件或目录")

    def _target(self, path: str) -> str:
        return os.path.join(self._root, *path.split("/"))

    def _add_dirs(self, paths: Iterable[str]) -> None:
        for path in paths:
            if path in self._dirs:
                continue
            if path in self._files:
                raise _invalid(f"{shown(path)} 既是文件又是目录")
            self._usage.add_dir()
            os.makedirs(self._target(path), OWNER_ALL, exist_ok=True)
            self._dirs.add(path)

    def _add_file(self, archive: tarfile.TarFile, member: tarfile.TarInfo) -> None:
        path = member.name
        if path in self._files or path in self._dirs or path == TMP_NAME:
            raise _invalid(f"{shown(path)} 重名")
        self._usage.add_file(member.size)
        self._stream.allow(member.size)
        source = archive.extractfile(member)
        if source is None:
            raise _invalid(f"读不出 {shown(path)}")
        with source, open(self._target(path), "xb") as sink:
            state = _copy(source, sink)
        if state.size != member.size:
            raise _invalid(f"{shown(path)} 不完整")
        self._files[path] = state


def _read_archive(stream: _Metered, root: str) -> Tree:
    unpacker = _Unpacker(root, stream)
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            unpacker.add(archive, member)
        end = archive.offset
    while stream.read(COPY_CHUNK):  # 读到 gzip 流的末尾，它的校验和才查得到
        continue
    if stream.data_end > end:  # tarfile 遇到坏的头会当作归档结束，后面的条目就悄悄丢了
        raise _invalid("归档的末尾有多余的数据")
    return unpacker.tree()


def unpack(data: bytes, root: str) -> Tree:
    """把快照解到 root 下，返回解出来的内容；空的快照什么都不做。"""
    if len(data) > SNAPSHOT_MAX_BYTES:
        raise _invalid(f"超过 {SNAPSHOT_MAX_BYTES} 字节")
    if not data:
        return Tree()
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as plain:
            return _read_archive(_Metered(plain), root)
    except BAD_SNAPSHOT as exc:
        raise _invalid(f"读不出来（{type(exc).__name__}）") from None
    except OSError as exc:
        if exc.errno in UNFIT_ERRNOS:
            raise _invalid(UNFIT_ERRNOS[exc.errno]) from None
        raise SetupError(f"写不了 {root}：{exc}") from exc


# ---------------------------------------------------------------- 扫描与比对


def _unlock(path: str, mode: int, wanted: int) -> None:
    """脚本把自己的文件、目录改得读不了时，加回属主的权限：属主就是运行器这个用户。"""
    if mode & wanted != wanted:
        os.chmod(path, stat.S_IMODE(mode) | wanted)


def _walk(root: str) -> Iterator[tuple[str, os.DirEntry[str]]]:
    """root 下的普通文件和目录，（相对路径，条目）；跳过顶层的 tmp、链接和特殊文件。"""
    _unlock(root, os.stat(root).st_mode, OWNER_ALL)
    pending = [""]
    while pending:
        prefix = pending.pop()
        with os.scandir(os.path.join(root, prefix)) as found:
            for entry in found:
                path = prefix + entry.name
                is_dir = entry.is_dir(follow_symlinks=False)
                if path == TMP_NAME or not (is_dir or entry.is_file(follow_symlinks=False)):
                    continue
                yield path, entry
                if is_dir:
                    pending.append(f"{path}/")


def _open_file(root: str, path: str) -> IO[bytes]:
    """只读打开工作区里的一个文件，不跟随链接。"""
    return os.fdopen(os.open(os.path.join(root, path), OPEN_FLAGS), "rb")


def _hash(root: str, path: str) -> FileState:
    with _open_file(root, path) as source:
        return _copy(source)


def _scan(root: str) -> Tree:
    usage = _Usage(_too_large)
    names: list[str] = []
    dirs: set[str] = set()
    for path, entry in _walk(root):
        problem = workspace_path_problem(path)
        if problem is not None:
            raise BundleError(OUTPUT_INVALID, f"工作区里的路径{problem}：{shown(path)}")
        info = entry.stat(follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            usage.add_dir()
            _unlock(entry.path, info.st_mode, OWNER_ALL)
            dirs.add(path)
        else:
            usage.add_file(info.st_size)
            _unlock(entry.path, info.st_mode, OWNER_READ)
            names.append(path)
    return Tree(files={path: _hash(root, path) for path in names}, dirs=frozenset(dirs))


def scan(root: str) -> Tree:
    """执行后的工作区。先按大小和个数查上限，再读内容。

    超过上限是 WORKSPACE_TOO_LARGE，有存不进快照的文件名是 OUTPUT_INVALID，都抛 BundleError。
    """
    try:
        return _scan(root)
    except OSError as exc:
        raise SetupError(f"读不了工作区：{exc}") from exc


def diff(before: Mapping[str, FileState], after: Mapping[str, FileState]) -> list[ChangeInfo]:
    """两次之间变了的文件，按路径排序。"""
    changes: list[ChangeInfo] = []
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        if new is None:
            changes.append({"path": path, "size": 0, "kind": "deleted"})
        elif old is None:
            changes.append({"path": path, "size": new.size, "kind": "added"})
        elif old != new:
            changes.append({"path": path, "size": new.size, "kind": "modified"})
    return changes


# ---------------------------------------------------------------- 打包


class _Sink:
    """收压缩后的字节。超过快照的上限时只记下来、不再留：在 write 里抛，gzip 收尾时会再写一遍。"""

    def __init__(self) -> None:
        self._data = bytearray()
        self._full = False

    def write(self, data: bytes, /) -> int:
        self._full = self._full or len(self._data) + len(data) > SNAPSHOT_MAX_BYTES
        if not self._full:
            self._data += data
        return len(data)

    def flush(self) -> None:
        return None

    def ensure_room(self) -> None:
        if self._full:
            raise _too_large(f"快照压缩后超过 {SNAPSHOT_MAX_BYTES} 字节")

    def getvalue(self) -> bytes:
        self.ensure_room()
        return bytes(self._data)


class _Source:
    """tarfile 从这里读文件内容；压缩后已经超过上限就停下，不把剩下的读完。"""

    def __init__(self, source: _Readable, sink: _Sink) -> None:
        self._source = source
        self._sink = sink

    def read(self, size: int = -1, /) -> bytes:
        self._sink.ensure_room()
        return self._source.read(size)


def _member(path: str, size: int | None) -> tarfile.TarInfo:
    """size 为空的是目录。除了路径、类型、大小都是固定值：TarInfo 的属主和时间默认就是 0。"""
    member = tarfile.TarInfo(path)
    member.type = tarfile.DIRTYPE if size is None else tarfile.REGTYPE
    member.mode = DIR_MODE if size is None else FILE_MODE
    member.size = size or 0
    return member


def _write_archive(archive: tarfile.TarFile, root: str, tree: Tree, sink: _Sink) -> None:
    for path in sorted([*tree.files, *tree.dirs]):
        state = tree.files.get(path)
        if state is None:
            archive.addfile(_member(path, None))
            continue
        with _open_file(root, path) as source:
            archive.addfile(_member(path, state.size), _Source(source, sink))


def pack(root: str, tree: Tree) -> bytes:
    """把 tree 里的文件和目录打成 tar.gz；压缩后超过上限抛 BundleError(WORKSPACE_TOO_LARGE)。"""
    sink = _Sink()
    try:
        with (
            gzip.GzipFile("", "wb", COMPRESS_LEVEL, fileobj=sink, mtime=0) as packed,
            tarfile.open(fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as archive,
        ):
            _write_archive(archive, root, tree, sink)
    except OSError as exc:
        raise SetupError(f"打包工作区失败：{exc}") from exc
    return sink.getvalue()
