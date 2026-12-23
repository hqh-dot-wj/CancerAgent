"""JSON 的边界检查：执行请求里的参数和配置（4.3）、结果帧里的返回值（5.4）都用它。

- 解析一律严格：UTF-8，拒绝 NaN、Infinity 这类非标准字面量，嵌套太深时不抛 RecursionError；
- 嵌套层数只数容器：根对象算第 1 层，标量不加层；
- 遍历用显式的栈，不递归。
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import NoReturn

from runner.protocol import MAX_SAFE_INTEGER

ScalarCheck = Callable[[object], str | None]


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"非标准的 JSON 字面量：{name}")


def loads_strict(raw: bytes) -> object:
    """严格解析一段 JSON；不合格时抛 ValueError（UnicodeDecodeError 也是 ValueError）。"""
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except RecursionError as exc:
        raise ValueError("嵌套太深") from exc


def dumps_compact(value: object) -> bytes:
    """紧凑、保留非 ASCII 的 UTF-8；有 NaN 时抛 ValueError，有孤立代理项时抛 UnicodeEncodeError。"""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return text.encode("utf-8")


def _children(item: object) -> list[object] | None:
    if isinstance(item, dict):
        return [*item.keys(), *item.values()]
    if isinstance(item, list):
        return item
    return None


def finite_number(item: object) -> str | None:
    """请求里的标量：只要求浮点数是有限的（1e400 会被解析成无穷大）。"""
    if isinstance(item, float) and not math.isfinite(item):
        return "有非有限的数"
    return None


def utf8_text(text: str) -> str:
    """能按 UTF-8 编码的文本：孤立的代理项换成 ?。protobuf 的 string 字段只收合法的 UTF-8。"""
    return text.encode("utf-8", errors="replace").decode("utf-8")


def _string_problem(text: str) -> str | None:
    if "\x00" in text:
        return "字符串里有 \\u0000"
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return "字符串不能按 UTF-8 编码"
    return None


def output_scalar(item: object) -> str | None:
    """返回值里的标量（5.4）：整数在 ±(2^53−1) 之内，字符串和键里没有 \\u0000、能按 UTF-8 编码，
    数是有限的。"""
    if isinstance(item, str):
        return _string_problem(item)
    if isinstance(item, bool) or item is None or isinstance(item, dict | list):
        return None
    if isinstance(item, int):
        return "整数超出 ±(2^53−1)" if abs(item) > MAX_SAFE_INTEGER else None
    if isinstance(item, float):
        return finite_number(item)
    return "不是 JSON 值"


def walk_problem(value: object, *, max_depth: int, scalar: ScalarCheck) -> str | None:
    """不合格的原因；合格返回 None。"""
    stack: list[tuple[object, int]] = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        problem = scalar(item)
        if problem is not None:
            return problem
        children = _children(item)
        if children is None:
            continue
        if depth > max_depth:
            return f"嵌套超过 {max_depth} 层"
        stack.extend((child, depth + 1) for child in children)
    return None
