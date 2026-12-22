"""别名与函数名（docs/design/toolhub-v1.md 第 7.2 节，agent-v1.md 第 7 节）。

函数名 = 别名 + "__" + 操作部分，匹配 ^[a-zA-Z][a-zA-Z0-9_]{0,63}$，同一个智能体内唯一。
在操作被启用到绑定上时生成，存进 tool_binding_operation，之后不再重算：多轮对话的历史里
引用的函数名才不会失效。这里只有纯函数，「这个智能体里已有哪些名字」由调用方查好传进来。

和 7.2 字面写法不同的两处（为了名字合法、可读）：
- 别名：工具名取出来的部分以数字开头时，去掉开头的数字和下划线，剩下的以字母开头才用；
  不填别名、取出来的别名已被这个智能体占用时，末尾加序号（crm → crm2），截短到 16 位以内；
- 冲突后缀：把名字截到 57 位再接 "_" 和 6 位十六进制，名字本来就是 64 位时正好是「末尾 7 位
  换成后缀」；短名字直接追加，不截掉原来的末尾（截掉会丢掉操作名，甚至只剩下划线开头）。
  后缀取 SHA-256(binding_id + "\\n" + 操作名) 的前 6 位；还撞上时依次取后面的 6 位。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Iterable
from itertools import count

from app.toolhub.tables import ALIAS_MAX_LENGTH, FUNCTION_NAME_MAX_LENGTH

__all__ = [
    "FALLBACK_ALIAS",
    "SEPARATOR",
    "alias_from_tool_name",
    "assign_function_names",
    "base_function_name",
    "operation_part",
    "suffixed_function_name",
    "unique_alias",
]

FALLBACK_ALIAS = "tool"
SEPARATOR = "__"
OPERATION_FALLBACK = "op"
SUFFIX_SEPARATOR = "_"
SUFFIX_HEX_LENGTH = 6
# 一个 SHA-256 十六进制串里能取出的后缀个数
SUFFIX_WINDOWS = hashlib.sha256().digest_size * 2 // SUFFIX_HEX_LENGTH
_SUFFIX_LENGTH = len(SUFFIX_SEPARATOR) + SUFFIX_HEX_LENGTH
_ALIAS_SEPARATOR = "_"
_LEADING_NON_LETTERS = "0123456789_"

_ASCII_WORDS = re.compile(r"[A-Za-z0-9]+")
_NON_WORD = re.compile(r"[^A-Za-z0-9_]")
_UNDERSCORES = re.compile(r"_+")


def alias_from_tool_name(tool_name: str) -> str | None:
    """工具名里的 ASCII 字母和数字，转小写，各段用 _ 连接，截到 16 位，再去掉末尾的 _。

    取不出以字母开头的部分（比如中文名、只有数字）时返回 None，由调用方用 tool 加序号。
    """
    joined = _ALIAS_SEPARATOR.join(_ASCII_WORDS.findall(tool_name)).lower()
    alias = joined.lstrip(_LEADING_NON_LETTERS)[:ALIAS_MAX_LENGTH].rstrip(_ALIAS_SEPARATOR)
    return alias or None


def _numbered(base: str, number: int) -> str:
    suffix = str(number)
    head = base[: ALIAS_MAX_LENGTH - len(suffix)].rstrip(_ALIAS_SEPARATOR)
    return f"{head}{suffix}"


def unique_alias(base: str | None, taken: Collection[str]) -> str:
    """不填别名时用：base 没被占用就用它，否则末尾加最小的未用序号；base 为空时是 tool1、tool2……"""
    if base is not None and base not in taken:
        return base
    stem, first = (base, 2) if base is not None else (FALLBACK_ALIAS, 1)
    candidates = (_numbered(stem, number) for number in count(first))
    return next(name for name in candidates if name not in taken)


def operation_part(operation: str) -> str:
    """[A-Za-z0-9_] 以外的字符换成 _，连续的 _ 合成一个，去掉首尾的 _；为空时用 op。"""
    part = _UNDERSCORES.sub("_", _NON_WORD.sub("_", operation)).strip("_")
    return part or OPERATION_FALLBACK


def base_function_name(alias: str, operation: str) -> str:
    """别名 + "__" + 操作部分；超过 64 位时截断操作部分（截断处的 _ 去掉）。"""
    name = f"{alias}{SEPARATOR}{operation_part(operation)}"
    if len(name) <= FUNCTION_NAME_MAX_LENGTH:
        return name
    return name[:FUNCTION_NAME_MAX_LENGTH].rstrip("_")


def suffixed_function_name(name: str, binding_id: str, operation: str, window: int = 0) -> str:
    """冲突时的名字：截到 57 位，接 "_" 和 SHA-256(binding_id + "\\n" + 操作名) 的 6 位十六进制。

    window 是第几段 6 位（0 是前 6 位），前面的还撞上时调用方依次加 1。
    """
    digest = hashlib.sha256(f"{binding_id}\n{operation}".encode()).hexdigest()
    start = window * SUFFIX_HEX_LENGTH
    suffix = SUFFIX_SEPARATOR + digest[start : start + SUFFIX_HEX_LENGTH]
    return name[: FUNCTION_NAME_MAX_LENGTH - _SUFFIX_LENGTH] + suffix


def _free_name(alias: str, binding_id: str, operation: str, used: Collection[str]) -> str:
    name = base_function_name(alias, operation)
    if name not in used:
        return name
    for window in range(SUFFIX_WINDOWS):
        candidate = suffixed_function_name(name, binding_id, operation, window)
        if candidate not in used:
            return candidate
    # 十段 24 位的后缀全都撞上，实际不会发生
    raise RuntimeError(f"函数名冲突无法消解：{name}")


def assign_function_names(
    alias: str, binding_id: str, operations: Iterable[str], taken: Collection[str]
) -> dict[str, str]:
    """给新启用的操作分函数名，按 operations 的顺序，前面分到的名字也算已占用。

    taken 是这个智能体里已有的函数名（不含这次从绑定里去掉的）。返回 操作名 → 函数名。
    """
    used = set(taken)
    names: dict[str, str] = {}
    for operation in operations:
        name = _free_name(alias, binding_id, operation, used)
        used.add(name)
        names[operation] = name
    return names
