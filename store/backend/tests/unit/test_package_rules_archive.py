"""压缩包的严格解析：格式不对时只报一处，path 为空串（docs/design/store-v1.md 3.5）。"""

from __future__ import annotations

import io
import struct
import tracemalloc
import zipfile
import zlib
from dataclasses import replace
from typing import Any

import pytest

from app.packages import rules
from tests.support.package_rules import (
    DEFLATED,
    DESCRIPTOR_FLAG,
    STORED,
    UTF8_FLAG,
    ZIP64_LOCATOR,
    Item,
    build_zip,
    deflate,
    package_items,
)
from tests.support.rule_issues import package_issues

pytestmark = [pytest.mark.unit, pytest.mark.security]

ARCHIVE_INVALID = [("PACKAGE_ARCHIVE_INVALID", "")]
EXTRA = b"\x99\x99\x04\x00abcd"  # 不认识的扩展字段，写法是对的


def _package(**changes: Any) -> bytes:
    """合规的函数包，改动第二个条目。"""
    items = package_items("function")
    items[1] = replace(items[1], content=b"VALUE = 1\n")
    items[1] = replace(items[1], **changes)
    return build_zip(items)


class _Stream(io.RawIOBase):
    """不能回头改的输出流，zipfile 会把大小写进数据描述符。"""

    def __init__(self) -> None:
        self.data = b""

    def writable(self) -> bool:
        return True

    def write(self, chunk: Any) -> int:
        self.data += bytes(chunk)
        return len(chunk)


# ---------------------------------------------------------------- 合规的写法


def test_archive_written_by_zipfile() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.mkdir("src")
        for item in package_items("function"):
            archive.writestr(item.raw_name.decode(), item.content)
    assert package_issues(buffer.getvalue()) == []


def test_archive_written_to_a_stream() -> None:
    stream = _Stream()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in package_items("function"):
            archive.writestr(item.raw_name.decode(), item.content)
    assert b"PK\x07\x08" in stream.data
    assert package_issues(stream.data) == []


@pytest.mark.parametrize("signature", [b"", b"PK\x07\x08"])
@pytest.mark.parametrize("blank", [True, False])
def test_data_descriptor(signature: bytes, blank: bool) -> None:
    content = b"VALUE = 1\n"
    sizes = (zlib.crc32(content), len(deflate(content)), len(content))
    local = {"crc": 0, "packed": 0, "size": 0} if blank else {}
    flags = {"flags": DESCRIPTOR_FLAG}
    tail = signature + struct.pack("<3I", *sizes)
    assert package_issues(_package(tail=tail, local=flags | local, central=flags)) == []


@pytest.mark.parametrize("method", [STORED, DEFLATED])
def test_compression_methods(method: int) -> None:
    assert package_issues(_package(method=method)) == []


def test_harmless_differences() -> None:
    """压缩级别的标志位、时间、扩展字段都不影响内容。"""
    flags = {"flags": 0x0006}
    data = _package(extra=EXTRA, local=flags | {"time": 1}, central=flags | {"needed": 63})
    assert package_issues(data) == []


# ---------------------------------------------------------------- 整个文件


@pytest.mark.parametrize(
    "data", [b"", b"PK", b"plain text, long enough to hold a record", b"PK\x03\x04" + b"\x00" * 64]
)
def test_not_a_zip(data: bytes) -> None:
    assert package_issues(data) == ARCHIVE_INVALID


def test_empty_archive_has_no_manifest() -> None:
    assert package_issues(build_zip([])) == [("PACKAGE_FILE_MISSING", "manifest.json")]


@pytest.mark.parametrize(
    "options",
    [
        {"prefix": b"#!/usr/bin/env python\n"},
        {"prefix": b"PK\x03\x04"},
        {"gap": b"\x00"},
        {"trailing": b"\x00"},
        {"trailing": b"note", "end": {"comment_length": 3}},
        {"trailing": b"note", "end": {"comment_length": 5}},
        {"trailing": b"PK\x05\x06", "end": {"comment_length": 4}},
        {"trailing": build_zip([]), "end": {"comment_length": 22}},
        {"end": {"signature": b"PK\x05\x05"}},
        {"end": {"disk": 1}},
        {"end": {"directory_disk": 1}},
        {"end": {"entries_on_disk": 1}},
        {"end": {"entries": 2, "entries_on_disk": 2}},
        {"end": {"entries": 4, "entries_on_disk": 4}},
        {"end": {"entries": 0xFFFF, "entries_on_disk": 0xFFFF}},
        {"end": {"directory_offset": 0}},
        {"end": {"directory_size": 0}},
        {"end": {"directory_offset": 0xFFFFFFFF, "directory_size": 0xFFFFFFFF}},
    ],
    ids=str,
)
def test_file_structure(options: dict[str, Any]) -> None:
    assert package_issues(build_zip(package_items("function"), **options)) == ARCHIVE_INVALID


@pytest.mark.parametrize("comment", [b"note", b"\x00" * 0xFFFF, b"PK\x05"])
def test_comment_of_the_archive(comment: bytes) -> None:
    """git archive 会把提交号写在注释里：长度声明过，不算多余的数据。"""
    end = {"comment_length": len(comment)}
    data = build_zip(package_items("function"), end=end, trailing=comment)
    assert package_issues(data) == []


@pytest.mark.parametrize(
    "tail",
    [{"comment": ZIP64_LOCATOR}, {"extra": b"\x99\x99\x14\x00" + ZIP64_LOCATOR}],
    ids=["comment", "extra"],
)
def test_zip64_locator_before_the_end_record(tail: dict[str, bytes]) -> None:
    """结束记录前面的 20 个字节像 ZIP64 的定位记录，哪怕它是最后一个条目的注释或扩展字段。"""
    items = package_items("function")
    items[-1] = replace(items[-1], **tail)
    assert package_issues(build_zip(items)) == ARCHIVE_INVALID


def test_zip64_signature_elsewhere() -> None:
    """不在那个位置上就没有含义，zipfile 也不看。"""
    items = package_items("function")
    items[0] = replace(items[0], comment=ZIP64_LOCATOR)
    items[-1] = replace(items[-1], comment=ZIP64_LOCATOR + b"\x00")
    data = build_zip(items, end={"comment_length": 20}, trailing=ZIP64_LOCATOR)
    assert package_issues(data) == []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        read = {info.filename: archive.read(info) for info in archive.infolist()}
    assert read == rules.read_package_files(data)


def test_two_end_records() -> None:
    data = build_zip(package_items("function"))
    assert package_issues(data + build_zip([])) == ARCHIVE_INVALID


# ---------------------------------------------------------------- 文件头


@pytest.mark.parametrize(
    "local",
    [
        {"signature": b"PK\x01\x02"},
        {"flags": 0x0002},
        {"flags": UTF8_FLAG},
        {"method": STORED},
        {"crc": 1},
        {"packed": 1},
        {"size": 1},
        {"crc": 0, "packed": 0, "size": 0},
        {"name_length": 0},
        {"extra_length": 4},
    ],
    ids=str,
)
def test_local_header_differs(local: dict[str, Any]) -> None:
    assert package_issues(_package(local=local)) == ARCHIVE_INVALID


@pytest.mark.parametrize(
    "head",
    [
        {"flags": 0x0001},
        {"flags": 0x0041},
        {"flags": 0x2000},
        {"flags": 0x0020},
        {"method": 12},
        {"method": 14},
        {"method": STORED},
        {"needed": 64},
        {"packed": 0xFFFFFFFF, "size": 0xFFFFFFFF},
    ],
    ids=str,
)
def test_unsupported_header(head: dict[str, Any]) -> None:
    """两处文件头写得一样，但是加密、别的压缩方式、ZIP64 这些不收。"""
    assert package_issues(_package(local=head, central=head)) == ARCHIVE_INVALID


@pytest.mark.parametrize(
    "central",
    [{"signature": b"PK\x03\x04"}, {"disk": 1}, {"offset": 1}, {"offset": 0}, {"name_length": 9}]
    + [{"offset": 0xFFFFFFFF}, {"extra_length": 1}, {"comment_length": 1}],
    ids=str,
)
def test_central_header(central: dict[str, Any]) -> None:
    assert package_issues(_package(central=central)) == ARCHIVE_INVALID


def test_entry_comment() -> None:
    assert package_issues(_package(comment=b"note")) == []


def test_empty_name() -> None:
    assert package_issues(build_zip([*package_items("function"), Item("")])) == ARCHIVE_INVALID


def test_same_name_twice() -> None:
    items = package_items("function")
    again = replace(items[1], content=b"VALUE = 2\n")
    assert package_issues(build_zip([*items, again])) == ARCHIVE_INVALID


def test_overlapping_entries() -> None:
    """两个条目指向同一份数据：目录里看是两个文件，实际只有一份。"""
    items = package_items("function")
    shared = Item("src/text_tools/again.py", items[0].content, central={"offset": 0})
    assert package_issues(build_zip([*items, shared])) == ARCHIVE_INVALID


@pytest.mark.parametrize(
    "extra",
    [
        b"\x01\x00\x08\x00" + b"\x00" * 8,  # ZIP64
        b"\x75\x70\x05\x00\x01" + b"\x00" * 4,  # Unicode 路径
        b"\x99\x99\x08\x00abcd",  # 长度超出
        b"\x99\x99\x00",  # 不完整
    ],
)
def test_extra_fields(extra: bytes) -> None:
    assert package_issues(_package(extra=extra)) == ARCHIVE_INVALID


@pytest.mark.parametrize("tail", [b"", b"\x00" * 12, b"PK\x07\x08" + b"\x00" * 12, b"\x00"])
def test_wrong_descriptor(tail: bytes) -> None:
    flags = {"flags": DESCRIPTOR_FLAG}
    assert package_issues(_package(tail=tail, local=flags, central=flags)) == ARCHIVE_INVALID


# ---------------------------------------------------------------- 内容


@pytest.mark.parametrize(
    "packed",
    [
        b"\x00",
        b"not deflate",
        deflate(b"VALUE = 1\n")[:-1],
        deflate(b"VALUE = 1\n") + b"\x00",
        deflate(b"VALUE = 2\n"),
        deflate(b"VALUE = 1"),
        deflate(b"VALUE = 1\n\n"),
    ],
)
def test_content_differs_from_header(packed: bytes) -> None:
    assert package_issues(_package(packed=packed)) == ARCHIVE_INVALID


def test_checksum_covers_every_entry() -> None:
    """清单、多出来的文件、路径不合规的条目，内容坏了都只报压缩包这一处。"""
    for name in ("manifest.json", "setup.py", "src/../a.py", "skills/x/y.md"):
        broken = Item(name, b"{}", local={"crc": 1}, central={"crc": 1})
        assert package_issues(build_zip(package_items("function", broken))) == ARCHIVE_INVALID


def test_inflating_stops_at_the_declared_size() -> None:
    """声明 10 个字节，实际能解出 16 MiB：解到比声明的多一个字节就停。"""
    sizes = {"size": 10}
    bomb = Item("src/big.txt", b"\x20" * (16 << 20), local=sizes, central=sizes)
    data = build_zip(package_items("function", bomb))
    del bomb
    tracemalloc.start()
    try:
        assert package_issues(data) == ARCHIVE_INVALID
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 1 << 20


# ---------------------------------------------------------------- 只用于检查过的包的几个函数


def test_reading_functions_refuse_broken_archives() -> None:
    data = build_zip(package_items("function"), trailing=b"tail")
    for read in (rules.read_identity, rules.list_package_files, rules.read_package_files):
        with pytest.raises(rules.PackageRejected):
            read(data)
    with pytest.raises(rules.PackageRejected):
        rules.read_package_file(data, "manifest.json")
