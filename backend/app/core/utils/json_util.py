"""基于 orjson 的高性能 JSON 编解码工具。"""

from __future__ import annotations

from typing import Any

import orjson


def dumps_bytes(obj: Any, *, sort_keys: bool = False) -> bytes:
    """将对象高速序列化为 UTF-8 JSON 字节串（原生支持 UUID / datetime / dataclass）。"""
    option = orjson.OPT_UTC_Z
    if sort_keys:
        option |= orjson.OPT_SORT_KEYS
    return orjson.dumps(obj, option=option)


def dumps_str(obj: Any, *, sort_keys: bool = False) -> str:
    """将对象高速序列化为 JSON 字符串。"""
    return dumps_bytes(obj, sort_keys=sort_keys).decode("utf-8")


def loads(data: bytes | bytearray | memoryview | str) -> Any:
    """反序列化 JSON 字节或字符串。"""
    return orjson.loads(data)
