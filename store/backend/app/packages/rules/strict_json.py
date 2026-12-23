"""严格地读 JSON（docs/design/store-v1.md 3.2）：清单在仓库和平台要解析出同一个结果。

拒绝重复的键、NaN、Infinity、大到变成无穷的小数、太深的嵌套，以及字符串里的 NUL 和不成对的代理字符：
后两样 JSON 语法允许，但数据库存不了，也编码不成 UTF-8。
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator
from typing import Any, NoReturn

DEPTH_MAX = 32
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")


class JsonRefused(ValueError):
    """不收的 JSON，说明给人看。"""


def load_strict(raw: bytes) -> Any:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise JsonRefused("要是 UTF-8") from exc
    if _depth(text) > DEPTH_MAX:
        raise JsonRefused(f"嵌套超过 {DEPTH_MAX} 层")
    try:
        value = json.loads(
            text,
            object_pairs_hook=_unique_keys,
            parse_constant=_refuse_constant,
            parse_float=_finite,
        )
    except JsonRefused:
        raise
    except ValueError as exc:
        raise JsonRefused("不是合法的 JSON") from exc
    if any(_UNSTORABLE.search(item) for item in strings_in(value)):
        raise JsonRefused("字符串里有 NUL 或者不成对的代理字符")
    return value


def _depth(text: str) -> int:
    """括号嵌套的最大层数，字符串里的不算。先数一遍，免得 json 递归太深。"""
    depth = deepest = 0
    in_string = escaped = False
    for char in text:
        if in_string:
            in_string = escaped or char != '"'
            escaped = char == "\\" and not escaped
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif char in "]}":
            depth -= 1
    return deepest


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise JsonRefused("有重复的键")
    return found


def _refuse_constant(name: str) -> NoReturn:
    raise JsonRefused(f"不能用 {name}")


def _finite(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise JsonRefused("数字太大")
    return value


def strings_in(value: Any) -> Iterator[str]:
    """键和值里的全部字符串。"""
    waiting = [value]
    while waiting:
        item = waiting.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            waiting += [*item, *item.values()]
        elif isinstance(item, list):
            waiting += item
