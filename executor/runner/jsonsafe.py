"""JSON 值的检查与文本的清理（5.4）。返回值由子进程序列化时查一次，运行器再查一次。

- 根必须是对象；不能有 NaN、Infinity；整数在 ±(2^53−1) 之内；
- 字符串和键里不能有 \\u0000 和单独的代理字符：PostgreSQL 的 jsonb 存不下，也编不成 UTF-8；
- 嵌套不超过 OUTPUT_MAX_DEPTH 层；序列化成紧凑的 JSON 后不超过上限。
超过大小是 OUTPUT_TOO_LARGE，其余不合格是 OUTPUT_INVALID。
"""

from __future__ import annotations

import json
import math
import re

from runner.protocol import MAX_SAFE_INTEGER, OUTPUT_INVALID, OUTPUT_MAX_DEPTH, OUTPUT_TOO_LARGE

UNSTORABLE = re.compile("[\x00\ud800-\udfff]")  # NUL 和单独的代理字符
SURROGATES = re.compile("[\ud800-\udfff]")
REPLACEMENT_CHAR = "\ufffd"
ELLIPSIS = "…"
UNSTORABLE_HINT = "\\u0000 或单独的代理字符"


class ValueProblem(Exception):
    """值不合格；code 是 OUTPUT_INVALID 或 OUTPUT_TOO_LARGE。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _reject_constant(name: str) -> object:
    raise ValueError(f"JSON 里不能有 {name}")


def loads_strict(text: str) -> object:
    """解析 JSON，不接受 NaN、Infinity、-Infinity。"""
    return json.loads(text, parse_constant=_reject_constant)


def dumps_compact(value: object) -> str:
    """紧凑的 JSON 文本：不转义非 ASCII 字符，不接受 NaN。大小都按它算。"""
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def utf8_size(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))


def clean_text(text: str) -> str:
    """把 NUL 和单独的代理字符换成 U+FFFD，文本才能存进 PostgreSQL、编成 UTF-8。"""
    return UNSTORABLE.sub(REPLACEMENT_CHAR, text)


def clip_chars(text: str, limit: int) -> str:
    """最多 limit 个字符，截掉的部分用省略号代替。"""
    if len(text) <= limit:
        return text
    return text[: limit - len(ELLIPSIS)] + ELLIPSIS


def _scalar_problem(value: object) -> str | None:
    if isinstance(value, str):
        return f"字符串里有 {UNSTORABLE_HINT}" if UNSTORABLE.search(value) else None
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return None if abs(value) <= MAX_SAFE_INTEGER else "整数超出 ±(2^53−1)"
    if isinstance(value, float):
        return None if math.isfinite(value) else "不能有 NaN 或 Infinity"
    return f"不是 JSON 值：{type(value).__name__}"


def _children(
    value: dict[object, object] | list[object], depth: int, path: str
) -> list[tuple[object, int, str]]:
    if isinstance(value, list):
        return [(child, depth + 1, f"{path}[{index}]") for index, child in enumerate(value)]
    children: list[tuple[object, int, str]] = []
    for key, child in value.items():
        if not isinstance(key, str) or UNSTORABLE.search(key):
            raise ValueProblem(OUTPUT_INVALID, f"{path} 的键里有 {UNSTORABLE_HINT}")
        children.append((child, depth + 1, f"{path}.{key}"))
    return children


def check_json_value(root: object, max_depth: int = OUTPUT_MAX_DEPTH) -> None:
    """检查 json.loads 得到的值；不合格抛 ValueProblem(OUTPUT_INVALID)。根对象算第 1 层。"""
    stack: list[tuple[object, int, str]] = [(root, 1, "$")]
    while stack:
        value, depth, path = stack.pop()
        if isinstance(value, dict | list):
            if depth > max_depth:
                raise ValueProblem(OUTPUT_INVALID, f"嵌套超过 {max_depth} 层：{path}")
            stack.extend(_children(value, depth, path))
            continue
        problem = _scalar_problem(value)
        if problem is not None:
            raise ValueProblem(OUTPUT_INVALID, f"{path}：{problem}")


def within_depth(root: object, max_depth: int) -> bool:
    """嵌套层数不超过 max_depth：只数对象和数组，根算第 1 层。"""
    stack: list[tuple[object, int]] = [(root, 1)]
    while stack:
        value, depth = stack.pop()
        if isinstance(value, dict):
            children = list(value.values())
        elif isinstance(value, list):
            children = value
        else:
            continue
        if depth > max_depth:
            return False
        stack.extend((child, depth + 1) for child in children)
    return True


def encode_output(value: object, max_bytes: int) -> str:
    """把返回值序列化成紧凑的 JSON 文本并检查；不合格抛 ValueProblem。"""
    if not isinstance(value, dict):
        raise ValueProblem(OUTPUT_INVALID, f"返回值要是 dict，实际是 {type(value).__name__}")
    try:
        text = dumps_compact(value)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueProblem(OUTPUT_INVALID, f"返回值不能转成 JSON：{exc}") from None
    size = utf8_size(text)
    if size > max_bytes:
        message = f"返回值序列化后有 {size} 字节，超过上限 {max_bytes} 字节"
        raise ValueProblem(OUTPUT_TOO_LARGE, message)
    check_json_value(loads_strict(text))
    return text
