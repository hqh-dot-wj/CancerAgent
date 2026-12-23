"""严格解析 zip（docs/design/store-v1.md 3.5 的「格式」一行）。

不用 zipfile：它容忍前后的多余数据和对不上的本地文件头，同一个文件换个程序解压，内容可能就不一样。
这里要求每个字节都有归属：各条目（本地文件头、数据、可能有的数据描述符）一个接一个，后面是中央目录，
最后是结束记录和它的注释，中间没有空隙，也不重叠。

包本身和它里面的 Office 文件（office.py）都用这一份。
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from typing import NamedTuple

STORED = 0
DEFLATED = 8

_END = struct.Struct("<4s4H2IH")
_CENTRAL = struct.Struct("<4s6H3I5H2I")
_LOCAL = struct.Struct("<4s5H3I2H")
_DESCRIPTOR = struct.Struct("<3I")
_EXTRA = struct.Struct("<2H")
_END_SIGNATURE = b"PK\x05\x06"
_CENTRAL_SIGNATURE = b"PK\x01\x02"
_LOCAL_SIGNATURE = b"PK\x03\x04"
_DESCRIPTOR_SIGNATURE = b"PK\x07\x08"

_FLAG_ENCRYPTED = 0x0001
_FLAG_DESCRIPTOR = 0x0008  # 大小和校验和写在数据后面，本地文件头里是 0
_FLAG_UTF8 = 0x0800
# 0x0002、0x0004 是 deflate 的压缩级别，不影响解压
_FLAGS_ALLOWED = 0x0002 | 0x0004 | _FLAG_DESCRIPTOR | _FLAG_UTF8

# 「需要的解压版本」的低字节，6.3 是规范里最高的；运行器用的 zipfile 也只认到这里
_NEEDED_MASK = 0xFF
_NEEDED_MAX = 63

# ZIP64 的定位记录紧挨在结束记录前面，长度固定
_ZIP64_LOCATOR = b"PK\x06\x07"
_ZIP64_LOCATOR_SIZE = 20
# 占位值：真正的数值在 ZIP64 的记录里
_ZIP64_COUNT = 0xFFFF
_ZIP64_SIZE = 0xFFFFFFFF
# 这两种扩展字段会改变条目的大小和文件名，有的程序认、有的不认；其余的（时间、用户号）都忽略
_EXTRA_REFUSED = {0x0001: "不支持 ZIP64", 0x7075: "文件名不能写在扩展字段里，要用 UTF-8 标志"}


class ArchiveInvalid(Exception):
    """不是合规的 zip，说明给人看。"""


class TooManyEntries(Exception):
    """条目数超过上限。"""


class _End(NamedTuple):
    signature: bytes
    disk: int
    directory_disk: int
    entries_on_disk: int
    entries: int
    directory_size: int
    directory_offset: int
    comment_length: int


class _Central(NamedTuple):
    signature: bytes
    made_by: int
    needed: int
    flags: int
    method: int
    time: int
    date: int
    crc: int
    packed: int
    size: int
    name_length: int
    extra_length: int
    comment_length: int
    disk: int
    internal: int
    attributes: int
    offset: int


class _Local(NamedTuple):
    signature: bytes
    needed: int
    flags: int
    method: int
    time: int
    date: int
    crc: int
    packed: int
    size: int
    name_length: int
    extra_length: int


class _Record(NamedTuple):
    """中央目录里的一条，和它原始的文件名。"""

    head: _Central
    name: bytes


@dataclass(frozen=True, slots=True)
class ArchiveEntry:
    """一个条目。start 是数据的起点；name_valid 为假时，name 只能拿来显示。"""

    name: str
    name_valid: bool
    method: int
    crc: int
    packed: int
    size: int
    attributes: int
    start: int

    @property
    def is_dir(self) -> bool:
        return self.name.endswith("/")


def parse_archive(data: bytes, *, entries_max: int) -> tuple[ArchiveEntry, ...]:
    """核对全部文件头，按中央目录的顺序返回条目。内容在 read_entry 里解压和校验。"""
    end, end_start = _end_record(data)
    if end.entries > entries_max:
        raise TooManyEntries
    records = _central_records(data, end, end_start)
    if len({record.name for record in records}) != len(records):
        raise ArchiveInvalid("有重复的文件名")
    return _located(data, records, end.directory_offset)


def read_entry(data: bytes, entry: ArchiveEntry) -> bytes:
    """解开一个条目。entry.size 要先和上限比过：解压到比它多一个字节就停，不会先整个解开。"""
    packed = data[entry.start : entry.start + entry.packed]
    content = packed if entry.method == STORED else _inflate(packed, entry.size)
    if len(content) != entry.size or zlib.crc32(content) != entry.crc:
        raise ArchiveInvalid("内容和文件头里的大小、校验和对不上")
    return content


def _inflate(packed: bytes, size: int) -> bytes:
    decoder = zlib.decompressobj(-zlib.MAX_WBITS)
    try:
        content = decoder.decompress(packed, size + 1)
    except zlib.error as exc:
        raise ArchiveInvalid("压缩的数据已经损坏") from exc
    if not decoder.eof or decoder.unused_data:
        raise ArchiveInvalid("压缩的数据和声明的大小对不上")
    return content


# ---------------------------------------------------------------- 结束记录和中央目录


def _end_record(data: bytes) -> tuple[_End, int]:
    """最后一个结束记录，它的注释要正好到文件末尾。git archive 会把提交号写在注释里。"""
    start = data.rfind(_END_SIGNATURE)
    if start < 0 or not data.startswith((_LOCAL_SIGNATURE, _END_SIGNATURE)):
        raise ArchiveInvalid("不是 zip 文件，或者开头有多余的数据")
    if start + _END.size > len(data):
        raise ArchiveInvalid("文件不完整")
    end = _End._make(_END.unpack_from(data, start))
    if start + _END.size + end.comment_length != len(data):
        raise ArchiveInvalid("末尾有多余的数据，或者有多个结束记录")
    if _ZIP64_COUNT in (end.entries, end.entries_on_disk) or _follows_locator(data, start):
        raise ArchiveInvalid("不支持 ZIP64")
    if end.disk or end.directory_disk or end.entries_on_disk != end.entries:
        raise ArchiveInvalid("不支持分卷")
    if end.directory_offset + end.directory_size != start:
        raise ArchiveInvalid("中央目录和结束记录对不上")
    return end, start


def _follows_locator(data: bytes, end_start: int) -> bool:
    """结束记录前面紧挨着的，是不是 ZIP64 的定位记录。

    运行器用的 zipfile 只看这个位置：是的话，就改用它指的另一份目录。这几个字节也可能是条目的注释、
    扩展字段，不拦的话，审核的和运行的就可能不是同一份内容。
    """
    position = end_start - _ZIP64_LOCATOR_SIZE
    return position >= 0 and data.startswith(_ZIP64_LOCATOR, position)


def _central_records(data: bytes, end: _End, stop: int) -> list[_Record]:
    records = []
    position = end.directory_offset
    for _ in range(end.entries):
        record, position = _central_record(data, position, stop)
        records.append(record)
    if position != stop:
        raise ArchiveInvalid("中央目录和结束记录对不上")
    return records


def _central_record(data: bytes, position: int, stop: int) -> tuple[_Record, int]:
    body = position + _CENTRAL.size
    if body > stop:
        raise ArchiveInvalid("中央目录不完整")
    head = _Central._make(_CENTRAL.unpack_from(data, position))
    name_end = body + head.name_length
    extra_end = name_end + head.extra_length
    after = extra_end + head.comment_length
    if head.signature != _CENTRAL_SIGNATURE or after > stop:
        raise ArchiveInvalid("中央目录不完整")
    _check_head(head)
    _check_extra(data[name_end:extra_end])
    return _Record(head, data[body:name_end]), after


def _check_head(head: _Central) -> None:
    if head.flags & _FLAG_ENCRYPTED:
        raise ArchiveInvalid("不能加密")
    if head.flags & ~_FLAGS_ALLOWED:
        raise ArchiveInvalid("条目用了不支持的标志位")
    if head.needed & _NEEDED_MASK > _NEEDED_MAX:
        raise ArchiveInvalid("条目要求的解压版本太高")
    if head.method not in (STORED, DEFLATED):
        raise ArchiveInvalid("压缩方式只能是 stored 或 deflate")
    if head.method == STORED and head.packed != head.size:
        raise ArchiveInvalid("没有压缩的条目，压缩前后的大小却不一样")
    if _ZIP64_SIZE in (head.packed, head.size, head.offset):
        raise ArchiveInvalid("不支持 ZIP64")
    if head.disk:
        raise ArchiveInvalid("不支持分卷")
    if not head.name_length:
        raise ArchiveInvalid("条目没有文件名")


def _check_extra(extra: bytes) -> None:
    """扩展字段要能正好读完，不能有会改变条目含义的。"""
    position = 0
    while position + _EXTRA.size <= len(extra):
        kind, length = _EXTRA.unpack_from(extra, position)
        if kind in _EXTRA_REFUSED:
            raise ArchiveInvalid(_EXTRA_REFUSED[kind])
        position += _EXTRA.size + length
    if position != len(extra):
        raise ArchiveInvalid("扩展字段不完整")


# ---------------------------------------------------------------- 本地文件头


def _located(data: bytes, records: list[_Record], directory: int) -> tuple[ArchiveEntry, ...]:
    """按在文件里的先后核对：第一个从 0 开始，每个正好到下一个的开头，最后一个到中央目录。"""
    ordered = sorted(records, key=lambda record: record.head.offset)
    bounds = [*(record.head.offset for record in ordered), directory]
    if bounds[0] != 0:
        raise ArchiveInvalid("开头有多余的数据")
    found = {
        record.name: _entry(data, record, stop)
        for record, stop in zip(ordered, bounds[1:], strict=True)
    }
    return tuple(found[record.name] for record in records)


def _entry(data: bytes, record: _Record, stop: int) -> ArchiveEntry:
    head = record.head
    body = head.offset + _LOCAL.size
    if body > stop:
        raise ArchiveInvalid("条目不完整，或者互相重叠")
    local = _Local._make(_LOCAL.unpack_from(data, head.offset))
    name_end = body + local.name_length
    start = name_end + local.extra_length
    finish = start + head.packed
    if data[body:name_end] != record.name or not _same_head(head, local):
        raise ArchiveInvalid("本地文件头和中央目录对不上")
    if finish > stop:
        raise ArchiveInvalid("条目不完整，或者互相重叠")
    _check_extra(data[name_end:start])
    _check_tail(data[finish:stop], head)
    name, valid = _decoded(record.name, head.flags)
    return ArchiveEntry(
        name=name,
        name_valid=valid,
        method=head.method,
        crc=head.crc,
        packed=head.packed,
        size=head.size,
        attributes=head.attributes,
        start=start,
    )


def _same_head(head: _Central, local: _Local) -> bool:
    if (local.signature, local.flags) != (_LOCAL_SIGNATURE, head.flags):
        return False
    given = (local.method, local.crc, local.packed, local.size)
    expected = (head.method, head.crc, head.packed, head.size)
    blank = (head.method, 0, 0, 0)
    return given == expected or bool(head.flags & _FLAG_DESCRIPTOR and given == blank)


def _check_tail(tail: bytes, head: _Central) -> None:
    """数据后面只能是数据描述符，标志位声明了才有；它自己的签名可有可无。"""
    allowed = [b""]
    if head.flags & _FLAG_DESCRIPTOR:
        descriptor = _DESCRIPTOR.pack(head.crc, head.packed, head.size)
        allowed = [descriptor, _DESCRIPTOR_SIGNATURE + descriptor]
    if tail not in allowed:
        raise ArchiveInvalid("条目之间有多余的数据，或者数据描述符对不上")


def _decoded(raw: bytes, flags: int) -> tuple[str, bool]:
    """文件名和它合不合规。不是 ASCII 又没有 UTF-8 标志的不收：各个程序会按不同的编码读。"""
    shown = raw.decode("utf-8", "backslashreplace")
    declared = raw.isascii() or bool(flags & _FLAG_UTF8)
    return shown, declared and shown.encode("utf-8") == raw
