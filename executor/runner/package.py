"""把制品（zip）解到 /pkg（docs/design/store-v1.md 3.5、8.2）。

仓库和平台已经按 3.5 查过全部规则，运行器执行前再查一遍会影响沙箱的几项：格式、加密、路径、
条目类型、大小、压缩比、条目数、重名。文件内容合不合规（扩展名、UTF-8、可执行文件头）不在这里查。
- 先把全部条目查完再写第一个文件：有一条不合规，就什么都不写；
- 只建目录、只用独占方式写新文件，不建链接，不认权限位，所以写不到 /pkg 外面；
- 边解边数，按声明的大小核对，CRC 由 zipfile 查。
不合规抛 BundleError(PACKAGE_INVALID)，写不了 /pkg 抛 SetupError。
"""

from __future__ import annotations

import io
import os
import stat
import struct
import zipfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

from runner.bundle import BundleError, package_path_problem, parent_dirs, shown
from runner.channel import SetupError
from runner.protocol import (
    PACKAGE_FILE_MAX_BYTES,
    PACKAGE_INVALID,
    PACKAGE_MAX_BYTES,
    PACKAGE_MAX_ENTRIES,
    PACKAGE_MAX_RATIO,
    PACKAGE_UNPACKED_MAX_BYTES,
)

COPY_CHUNK = 64 * 1024
SOURCE_DIR = "src"  # 函数包的代码
SKILLS_DIR = "skills"  # 技能包：下面恰好一个目录
DIR_MODE = 0o700

# 中央目录结束记录：签名、本盘号、中央目录所在盘号、本盘条目数、总条目数、
# 中央目录的大小和偏移、注释长度
END_RECORD = struct.Struct("<4s4H2LH")
END_SIGNATURE = b"PK\x05\x06"
# ZIP64 的定位记录：紧挨在结束记录前面，长度固定
ZIP64_LOCATOR = b"PK\x06\x07"
ZIP64_LOCATOR_BYTES = 20
# 标志位：0 加密，5 补丁数据，6 强加密，13 掩掉了文件头里的值
FORBIDDEN_FLAGS = 1 << 0 | 1 << 5 | 1 << 6 | 1 << 13
METHODS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
MODE_SHIFT = 16  # external_attr 的高 16 位是 Unix 的类型和权限
# zipfile 读到坏数据时抛的异常；加密是 RuntimeError，不支持的特性是 NotImplementedError
BAD_ZIP = (
    zipfile.BadZipFile,
    NotImplementedError,
    RuntimeError,
    ValueError,
    EOFError,
    struct.error,
    zlib.error,
)


@dataclass(frozen=True, slots=True)
class Directory:
    """结束记录里写着的中央目录。"""

    entries: int
    offset: int


@dataclass(frozen=True, slots=True)
class Entry:
    info: zipfile.ZipInfo
    path: str  # 目录去掉末尾的斜杠
    is_dir: bool


def _invalid(message: str) -> BundleError:
    return BundleError(PACKAGE_INVALID, f"包不合规：{message}")


def _check_end_record(data: bytes) -> Directory:
    """结束记录要正好在末尾，中央目录要紧挨着它；返回它写着的中央目录。

    前面、后面、中间多出来的数据，以及分卷，都会在这里对不上。ZIP64 要另外认：zipfile 看到结束记录
    前面有定位记录的签名，就改用那边写的中央目录，不管结束记录里写的是哪一份。
    """
    start = data.rfind(END_SIGNATURE)
    if start < 0 or len(data) - start < END_RECORD.size:
        raise _invalid("不是 zip")
    fields = END_RECORD.unpack_from(data, start)
    _, disk, first_disk, disk_entries, entries, size, offset, comment = fields
    if start + END_RECORD.size + comment != len(data):
        raise _invalid("末尾有多余的数据")
    if data[max(start - ZIP64_LOCATOR_BYTES, 0) : start].startswith(ZIP64_LOCATOR):
        raise _invalid("不支持 ZIP64")
    if disk or first_disk or disk_entries != entries:
        raise _invalid("不支持分卷")
    if offset + size != start:
        raise _invalid("中央目录的位置对不上")
    return Directory(entries=entries, offset=offset)


def _check_type(info: zipfile.ZipInfo, path: str, *, is_dir: bool) -> None:
    kind = stat.S_IFMT(info.external_attr >> MODE_SHIFT)
    wanted = stat.S_IFDIR if is_dir else stat.S_IFREG
    if kind not in (0, wanted):  # 0：打包的工具没写类型
        raise _invalid(f"{shown(path)} 不是普通文件或目录")


def _check_size(info: zipfile.ZipInfo, path: str, *, is_dir: bool) -> None:
    if info.flag_bits & FORBIDDEN_FLAGS:
        raise _invalid(f"{shown(path)} 加了密或用了不支持的特性")
    if info.compress_type not in METHODS:
        raise _invalid(f"{shown(path)} 的压缩方式不是 stored 或 deflate")
    if is_dir and info.file_size:
        raise _invalid(f"{shown(path)} 是目录，却带着内容")
    if info.file_size > PACKAGE_FILE_MAX_BYTES:
        raise _invalid(f"{shown(path)} 超过 {PACKAGE_FILE_MAX_BYTES} 字节")
    if info.file_size > info.compress_size * PACKAGE_MAX_RATIO:
        raise _invalid(f"{shown(path)} 的压缩比超过 {PACKAGE_MAX_RATIO}")


def _entry(info: zipfile.ZipInfo) -> Entry:
    """查一个条目。路径取文件头里的原样：filename 会被 zipfile 改写（系统分隔符、扩展字段）。"""
    name = info.orig_filename
    is_dir = name.endswith("/")
    path = name.removesuffix("/")
    problem = package_path_problem(path)
    if problem is not None:
        raise _invalid(f"路径{problem}：{shown(name)}")
    if info.filename != name:
        raise _invalid(f"{shown(name)} 在扩展字段里另有一个名字")
    _check_type(info, path, is_dir=is_dir)
    _check_size(info, path, is_dir=is_dir)
    return Entry(info=info, path=path, is_dir=is_dir)


def _check_names(entries: Sequence[Entry]) -> None:
    """忽略大小写不能重名；一个路径不能既是文件又是目录。"""
    seen: set[str] = set()
    for entry in entries:
        key = entry.path.casefold()
        if key in seen:
            raise _invalid(f"{shown(entry.path)} 重名")
        seen.add(key)
    parents = {parent for entry in entries for parent in parent_dirs(entry.path)}
    for entry in entries:
        if not entry.is_dir and entry.path in parents:
            raise _invalid(f"{shown(entry.path)} 既是文件又是目录")


def check_entries(archive: zipfile.ZipFile, declared: Directory) -> list[Entry]:
    """查完全部条目；不合规抛 BundleError。先核对 zipfile 读的就是结束记录里写的那一份中央目录。"""
    if archive.start_dir != declared.offset:
        raise _invalid("读到的中央目录不在结束记录写的位置")
    infos = archive.infolist()
    if len(infos) != declared.entries:
        raise _invalid("条目数和结束记录对不上")
    if len(infos) > PACKAGE_MAX_ENTRIES:
        raise _invalid(f"超过 {PACKAGE_MAX_ENTRIES} 个条目")
    entries = [_entry(info) for info in infos]
    _check_names(entries)
    if sum(info.file_size for info in infos) > PACKAGE_UNPACKED_MAX_BYTES:
        raise _invalid(f"解开后合计超过 {PACKAGE_UNPACKED_MAX_BYTES} 字节")
    return entries


def _write_file(archive: zipfile.ZipFile, entry: Entry, target: str) -> None:
    written = 0
    with archive.open(entry.info) as source, open(target, "xb") as sink:
        while chunk := source.read(COPY_CHUNK):
            written += len(chunk)
            if written > entry.info.file_size:
                break
            sink.write(chunk)
    if written != entry.info.file_size:
        raise _invalid(f"{shown(entry.path)} 的实际大小和声明的不一样")


def _write(archive: zipfile.ZipFile, entries: Sequence[Entry], root: str) -> None:
    for entry in entries:
        target = os.path.join(root, *entry.path.split("/"))
        os.makedirs(target if entry.is_dir else os.path.dirname(target), DIR_MODE, exist_ok=True)
        if not entry.is_dir:
            _write_file(archive, entry, target)


def unpack(data: bytes, root: str) -> None:
    """检查并解到 root（要是空目录）。不合规抛 BundleError，写不了抛 SetupError。"""
    if len(data) > PACKAGE_MAX_BYTES:
        raise _invalid(f"超过 {PACKAGE_MAX_BYTES} 字节")
    declared = _check_end_record(data)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            _write(archive, check_entries(archive, declared), root)
    except BAD_ZIP as exc:
        raise _invalid(f"读不出来（{type(exc).__name__}）") from None
    except OSError as exc:
        raise SetupError(f"写不了 {root}：{exc}") from exc


def skill_dir(root: str) -> str:
    """技能目录：skills/ 下恰好一个目录，别的都没有。"""
    base = os.path.join(root, SKILLS_DIR)
    try:
        with os.scandir(base) as found:
            entries = [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in found]
    except FileNotFoundError:
        entries = []
    except OSError as exc:
        raise SetupError(f"读不了 {base}：{exc}") from exc
    if len(entries) != 1 or not entries[0][1]:
        raise _invalid(f"{SKILLS_DIR}/ 下要恰好有一个目录")
    return os.path.join(base, entries[0][0])
