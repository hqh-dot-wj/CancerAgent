"""JSON 编解码工具，基于标准库 json。

原先用 orjson；2026-12 orjson 3.13.0 公布了多处越界读写，没有修复版本，改回标准库。
ETag 和幂等键按序列化结果算哈希，输出保持和原先一致：
- 紧凑格式，非 ASCII 字符原样输出；
- UTC 时间写成 `Z`，其他时区写偏移量；UUID、日期时间、枚举、数据类可以直接序列化；
- NaN 与 ±Infinity 写成 null。
解析时拒绝 NaN、Infinity 这类非标准字面量和非法的 UTF-8，错误统一是 `json.JSONDecodeError`。
"""

from __future__ import annotations

import dataclasses
import json
import math
from datetime import date, datetime, time
from enum import Enum
from typing import Any, NoReturn
from uuid import UUID

_SEPARATORS = (",", ":")
_UTC_OFFSET = "+00:00"
_UTC_SUFFIX = "Z"


def _iso_datetime(value: datetime) -> str:
    text = value.isoformat()
    if text.endswith(_UTC_OFFSET):
        return text.removesuffix(_UTC_OFFSET) + _UTC_SUFFIX
    return text


def _dataclass_fields(obj: Any) -> dict[str, Any]:
    return {field.name: getattr(obj, field.name) for field in dataclasses.fields(obj)}


def _encode_default(obj: Any) -> Any:
    """标准库不认识的类型：按 orjson 的写法转换，其余类型照旧报 TypeError。"""
    if isinstance(obj, datetime):
        return _iso_datetime(obj)
    if isinstance(obj, date | time):
        return obj.isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, Enum):
        return obj.value
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return _dataclass_fields(obj)
    raise TypeError(f"Type is not JSON serializable: {type(obj).__name__}")


def _finite(value: Any) -> Any:
    """把 NaN、±Infinity 换成 None；只在第一次编码因此失败时才走这里。"""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_finite(item) for item in value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _finite(_dataclass_fields(value))
    return value


def _encode(obj: Any, *, sort_keys: bool) -> str:
    # allow_nan=False 且不查循环引用：编码时报 ValueError 就只可能是遇到了非有限浮点数
    return json.dumps(
        obj,
        ensure_ascii=False,
        separators=_SEPARATORS,
        sort_keys=sort_keys,
        allow_nan=False,
        check_circular=False,
        default=_encode_default,
    )


def dumps_str(obj: Any, *, sort_keys: bool = False) -> str:
    """把对象序列化成紧凑的 JSON 字符串。"""
    try:
        return _encode(obj, sort_keys=sort_keys)
    except ValueError:
        return _encode(_finite(obj), sort_keys=sort_keys)


def dumps_bytes(obj: Any, *, sort_keys: bool = False) -> bytes:
    """把对象序列化成 UTF-8 编码的 JSON 字节串。"""
    return dumps_str(obj, sort_keys=sort_keys).encode("utf-8")


def _reject_constant(name: str) -> NoReturn:
    raise json.JSONDecodeError(f"非标准的 JSON 字面量：{name}", name, 0)


def loads(data: bytes | bytearray | memoryview | str) -> Any:
    """反序列化 JSON 字节或字符串。"""
    raw = data.tobytes() if isinstance(data, memoryview) else data
    try:
        return json.loads(raw, parse_constant=_reject_constant)
    except UnicodeDecodeError as exc:
        raise json.JSONDecodeError(f"不是合法的 UTF-8：{exc.reason}", "", exc.start) from exc
