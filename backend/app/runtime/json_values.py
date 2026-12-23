"""JSON 值里存不进库、发不成事件的三样：NUL、孤立的代理字符、套得太深的结构。

JSON 的转义写得出前两样（\\u0000、\\ud800），解析以后就留在字符串里：PostgreSQL 的 jsonb 不收 NUL，
代理字符连 UTF-8 都编不成。套得太深的，pydantic 转 JSON 时抛错。模型写的参数、工具返回的内容里都可能
有，带着它们发事件、存步骤、暂停、再调一次模型都会出错：
- 参数里有的不拿去调用，说明交回模型或者让节点失败（arguments_problem）；
- 只是显示的、交回模型的内容，这两类字符换成 U+FFFD（storable、storable_json）。
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from itertools import chain
from typing import Any

__all__ = [
    "MAX_DEPTH",
    "arguments_problem",
    "storable",
    "storable_json",
    "too_deep",
]

# pydantic 转 JSON 最多走 255 层，在 Windows 上是 99 层；值的外面还有事件、详情自己的几层
MAX_DEPTH = 64
# 说明里的参数名：模型给的，长的截短
SHOWN_NAME_MAX_CHARS = 64
REPLACEMENT_CHAR = "\ufffd"
_NUL = "\x00"
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")


def storable(text: str) -> str:
    return _UNSTORABLE.sub(REPLACEMENT_CHAR, text)


def _children(value: Any) -> Collection[Any]:
    """下一层：对象的键和值，数组的各项；别的没有下一层。"""
    if isinstance(value, Mapping):
        return (*value, *value.values())
    return value if isinstance(value, list | tuple) else ()


def _unstorable_in(value: Any) -> str | None:
    """键和值里（任意层）碰到的第一个存不下的字符。不用递归：模型给的 JSON 可以套得很深。"""
    waiting = [value]
    while waiting:
        item = waiting.pop()
        found = _UNSTORABLE.search(item) if isinstance(item, str) else None
        if found is not None:
            return found.group()
        waiting.extend(_children(item))
    return None


def too_deep(value: Any) -> bool:
    """对象、数组一共套了超过 MAX_DEPTH 层。"""
    layer: Collection[Any] = [value]
    for _ in range(MAX_DEPTH):
        layer = list(chain.from_iterable(map(_children, layer)))
    return any(isinstance(item, Mapping | list | tuple) for item in layer)


def _cleaned(value: Any) -> Any:
    """字符串和对象的键换好；下一层的值原样放进新的容器，留给 storable_json 接着换。"""
    if isinstance(value, str):
        return storable(value)
    if isinstance(value, Mapping):
        return {storable(key) if isinstance(key, str) else key: value[key] for key in value}
    return list(value) if isinstance(value, list | tuple) else value


def storable_json(value: Any) -> Any:
    """每一层的键和值都换；没有要换的就是原来的那个对象。"""
    if _unstorable_in(value) is None:
        return value
    whole = [value]
    waiting: list[dict[Any, Any] | list[Any]] = [whole]
    while waiting:
        box: Any = waiting.pop()
        for key in list(box) if isinstance(box, dict) else range(len(box)):
            box[key] = item = _cleaned(box[key])
            if isinstance(item, dict | list):
                waiting.append(item)
    return whole[0]


def arguments_problem(arguments: Mapping[str, Any]) -> str | None:
    """这几个参数为什么不能拿去调用：哪个参数里有哪一类字符，或者套得太深；没有问题时为 None。"""
    if too_deep(arguments):
        return f"参数嵌套超过 {MAX_DEPTH} 层，不能调用"
    for name, value in arguments.items():
        char = _unstorable_in({name: value})
        if char is None:
            continue
        kind = "有 NUL 字符" if char == _NUL else "有孤立的代理字符"
        shown = storable(name[:SHOWN_NAME_MAX_CHARS])
        return f"参数 {shown} 里{kind}（\\u{ord(char):04x}），不能调用"
    return None
