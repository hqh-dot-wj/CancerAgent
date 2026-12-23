"""包规则的测试数据：读 docs/api/agentpkg/vectors，按描述现造压缩包。

仓库的 tests/support/ 和平台的 tests/helpers/ 各有一份，内容相同。

压缩包不用 zipfile 写：build_zip 逐个字段拼文件头，local、central、end 里给的值直接盖掉算出来的，
这样才能造出各种不合规的包。内容都是最小的占位文字。
"""

from __future__ import annotations

import base64
import hashlib
import json
import struct
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

CONTRACT = next(
    parent / "docs/api/agentpkg"
    for parent in Path(__file__).parents
    if (parent / "docs/api/agentpkg").is_dir()
)
MANIFEST = b"manifest.json"
STORED = 0
DEFLATED = 8
UTF8_FLAG = 0x0800
DESCRIPTOR_FLAG = 0x0008
# ZIP64 的定位记录：签名，后面的字段都是 0
ZIP64_LOCATOR = b"PK\x06\x07" + b"\x00" * 16
DIRECTORY_MODE = 0o040755
FILE_MODE = 0o100644

_LOCAL = struct.Struct("<4s5H3I2H")
_CENTRAL = struct.Struct("<4s6H3I5H2I")
_END = struct.Struct("<4s4H2IH")
_UNIX = 3 << 8 | 20
_DATE = 0x0021  # 1980-01-01


# ---------------------------------------------------------------- 压缩包


@dataclass(frozen=True, slots=True)
class Item:
    """一个条目。packed、local_name 不给时按 content、name 算；tail 接在数据后面。"""

    name: str | bytes
    content: bytes = b""
    mode: int = 0
    method: int = DEFLATED
    packed: bytes | None = None
    local_name: bytes | None = None
    extra: bytes = b""
    comment: bytes = b""
    tail: bytes = b""
    local: Mapping[str, Any] = field(default_factory=dict)
    central: Mapping[str, Any] = field(default_factory=dict)

    @property
    def raw_name(self) -> bytes:
        return self.name.encode() if isinstance(self.name, str) else self.name

    @property
    def data(self) -> bytes:
        if self.packed is not None:
            return self.packed
        return self.content if self.method == STORED else deflate(self.content)


def deflate(content: bytes) -> bytes:
    encoder = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    return encoder.compress(content) + encoder.flush()


def _head(item: Item) -> dict[str, Any]:
    return {
        "needed": 20,
        "flags": 0 if item.raw_name.isascii() else UTF8_FLAG,
        "method": item.method,
        "time": 0,
        "date": _DATE,
        "crc": zlib.crc32(item.content),
        "packed": len(item.data),
        "size": len(item.content),
    }


def _local(item: Item) -> bytes:
    name = item.raw_name if item.local_name is None else item.local_name
    fields = {"signature": b"PK\x03\x04"} | _head(item)
    fields |= {"name_length": len(name), "extra_length": len(item.extra)} | dict(item.local)
    return _LOCAL.pack(*fields.values()) + name + item.extra + item.data + item.tail


def _central(item: Item, offset: int) -> bytes:
    fields = {"signature": b"PK\x01\x02", "made_by": _UNIX} | _head(item)
    fields |= {
        "name_length": len(item.raw_name),
        "extra_length": len(item.extra),
        "comment_length": len(item.comment),
        "disk": 0,
        "internal": 0,
        "attributes": item.mode << 16,
        "offset": offset,
    } | dict(item.central)
    return _CENTRAL.pack(*fields.values()) + item.raw_name + item.extra + item.comment


def build_zip(
    items: Iterable[Item],
    *,
    prefix: bytes = b"",
    gap: bytes = b"",
    trailing: bytes = b"",
    end: Mapping[str, Any] | None = None,
) -> bytes:
    """gap 夹在最后一个条目和中央目录之间；end 盖掉结束记录里的字段。"""
    body, directory = bytearray(prefix), bytearray()
    count = 0
    for item in items:
        directory += _central(item, len(body))
        body += _local(item)
        count += 1
    body += gap
    fields = {
        "signature": b"PK\x05\x06",
        "disk": 0,
        "directory_disk": 0,
        "entries_on_disk": count,
        "entries": count,
        "directory_size": len(directory),
        "directory_offset": len(body),
        "comment_length": 0,
    } | dict(end or {})
    return bytes(body + directory + _END.pack(*fields.values()) + trailing)


class Dice:
    """固定种子的伪随机数，每次跑都一样。"""

    def __init__(self, seed: str) -> None:
        self._seed = seed
        self._count = 0

    def below(self, stop: int) -> int:
        """0 到 stop - 1。"""
        self._count += 1
        digest = hashlib.sha256(f"{self._seed}:{self._count}".encode()).digest()
        return int.from_bytes(digest[:8]) % stop

    def pick[T](self, options: Sequence[T]) -> T:
        return options[self.below(len(options))]


def mutate(data: bytes, dice: Dice) -> bytes:
    """随机截断、改几个字节、删掉或者重复一段。"""
    start = dice.below(len(data))
    stop = min(start + 1 + dice.below(64), len(data))
    kind = dice.below(6)
    if kind == 0:
        return data[:start]
    if kind == 1:
        return data[:start] + data[stop:]
    if kind == 2:
        return data[:stop] + data[start:]
    changed = bytearray(data)
    for _ in range(kind - 2):
        changed[dice.below(len(data))] = dice.below(256)
    return bytes(changed)


ODD_VALUES: tuple[Any, ...] = (
    *(None, True, False, 0, -1, 30.0, 1.5, 10**30, "", " ", "a", "*", "字" * 300, "a.b", "a/b:c"),
    *(
        [],
        {},
        [1, 1.0, True],
        ["x"] * 25,
        [[[[[]]]]],
        {"": ""},
        {"type": "object"},
        {"a": {"b": []}},
    ),
    *({"type": "string", "enum": {}}, {"properties": {"a": None}, "type": "object"}),
)


def mutate_value(value: Any, dice: Dice) -> Any:
    """把 JSON 里随便一处换成奇怪的值，或者去掉、多出一个键。"""
    if not value or not isinstance(value, dict | list) or dice.below(4) == 0:
        return dice.pick(ODD_VALUES)
    if isinstance(value, list):
        index = dice.below(len(value))
        return [*value[:index], mutate_value(value[index], dice), *value[index + 1 :]]
    key = dice.pick(list(value))
    kind = dice.below(8)
    if kind == 0:
        return {name: item for name, item in value.items() if name != key}
    if kind == 1:
        return value | {
            dice.pick(("", "a/b", "$ref", "x-secret", "default")): dice.pick(ODD_VALUES)
        }
    return value | {key: mutate_value(value[key], dice)}


def splice(text: str, fragments: Sequence[str], dice: Dice) -> str:
    """在随便一处插进、或者盖上一小段。"""
    start = dice.below(len(text) + 1)
    return text[:start] + dice.pick(fragments) + text[start + dice.below(3) :]


# ---------------------------------------------------------------- 测试向量


def load_cases(name: str) -> list[dict[str, Any]]:
    path = CONTRACT / "vectors" / f"{name}.json"
    cases: list[dict[str, Any]] = json.loads(path.read_text("utf-8"))["cases"]
    return cases


def find_case(name: str, case: str) -> dict[str, Any]:
    return next(item for item in load_cases(name) if item["name"] == case)


def case_name(case: Mapping[str, Any]) -> str:
    return str(case["name"])


def expected_issues(case: Mapping[str, Any]) -> set[tuple[str, str]]:
    return {(item["code"], item["path"]) for item in case["issues"]}


def manifest_bytes(case: Mapping[str, Any]) -> bytes:
    if "raw" in case:
        return str(case["raw"]).encode()
    return json.dumps(case["manifest"], ensure_ascii=False).encode()


def _entry_content(entry: Mapping[str, Any]) -> bytes:
    if "fill" in entry:
        return bytes([entry["fill"]["byte"]]) * int(entry["fill"]["count"])
    if "base64" in entry:
        return base64.b64decode(entry["base64"])
    return str(entry.get("text", "")).encode()


def vector_items(case: Mapping[str, Any]) -> list[Item]:
    """向量里没写权限和类型的，按普通文件和目录算。"""
    return [
        Item(
            entry["path"],
            _entry_content(entry),
            mode=int(entry["mode"], 8) if "mode" in entry else _default_mode(entry),
        )
        for entry in case["entries"]
    ]


def _default_mode(entry: Mapping[str, Any]) -> int:
    return DIRECTORY_MODE if entry.get("directory") else FILE_MODE


def package_items(
    kind: str, *extra: Item, without: Iterable[str] = (), **fields: Any
) -> list[Item]:
    """向量里合规的包（function 或 skill）的条目，可以再改几处。

    extra 替换同名的条目，没有同名的接在后面；without 是去掉的条目；fields 盖掉清单里的字段，值为
    None 是去掉这个字段。
    """
    items = {item.raw_name: item for item in vector_items(find_case("archives", f"{kind}-ok"))}
    manifest = json.loads(items[MANIFEST].content) | fields
    manifest = {name: value for name, value in manifest.items() if value is not None}
    items[MANIFEST] = Item("manifest.json", json.dumps(manifest, ensure_ascii=False).encode())
    items |= {item.raw_name: item for item in extra}
    dropped = {name.encode() for name in without}
    return [item for name, item in items.items() if name not in dropped]


def package_zip(kind: str, *extra: Item, without: Iterable[str] = (), **fields: Any) -> bytes:
    return build_zip(package_items(kind, *extra, without=without, **fields))


def vector_archive(case: Mapping[str, Any]) -> bytes:
    """按 README 里 tamper 的说明，改一个条目或者整个文件。"""
    tamper = case.get("tamper")
    if tamper == "not-a-zip":
        return b"just some text, not an archive\n"
    items = vector_items(case)
    first = items[0]
    if tamper == "local-name-mismatch":
        name = first.raw_name
        items[0] = replace(first, local_name=bytes([name[0] ^ 1]) + name[1:])
    elif tamper == "duplicate-entry":
        items.append(first)
    elif tamper == "declared-size":
        items[0] = replace(first, central={"size": 1 << 30})
    elif tamper == "encrypted-flag":
        items[0] = replace(first, local={"flags": 1}, central={"flags": 1})
    elif tamper == "zip64-locator":
        items[-1] = replace(items[-1], comment=ZIP64_LOCATOR)
    return build_zip(items, trailing=b"tail" if tamper == "trailing-data" else b"")
