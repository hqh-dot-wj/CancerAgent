"""JSON Schema 校验器的运行骨架和取值比较（说明见 app/toolhub/execution/schemas.py）。

Run 是一次校验：根 schema（解析 $ref 用）、各关键字的检查函数、问题列表和步数预算；
At 是正在校验的值、它在实例里的位置和 schema 的深度。检查函数在 schemas.py、schema_keywords.py。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import Any, TypeGuard
from urllib.parse import unquote

__all__ = [
    "DEPTH_MAX",
    "NULL",
    "STEPS_MAX",
    "At",
    "Budget",
    "Check",
    "Run",
    "SchemaIssue",
    "canonical",
    "escape_token",
    "is_array",
    "is_integer",
    "is_multiple",
    "is_number",
    "json_shown",
    "kind_of",
    "resolve_ref",
    "shown",
    "type_matches",
    "type_names",
]

DEPTH_MAX = 64
STEPS_MAX = 100_000
NULL = "null"
# 说明里引用的名字、取值最长这么多字符；路径由参数的键拼成，最长这么多字符
_SHOWN_MAX = 64
_PATH_SHOWN_MAX = 160


@dataclass(frozen=True, slots=True)
class SchemaIssue:
    """一个问题：path 是出问题的值在实例里的 JSON Pointer，根为空串。说明里不带实例的取值。"""

    path: str
    message: str

    def __str__(self) -> str:
        path = self.path or "/"
        if len(path) > _PATH_SHOWN_MAX:
            path = path[: _PATH_SHOWN_MAX - 1] + "…"
        return f"{path}：{self.message}"


# ---------------------------------------------------------------- 取值的类型与比较


def is_number(value: object) -> TypeGuard[int | float]:
    return isinstance(value, int | float) and not isinstance(value, bool)


def is_integer(value: object) -> TypeGuard[int | float]:
    """JSON Schema 的 integer：1.0 也算。"""
    if isinstance(value, float):
        return value.is_integer()
    return isinstance(value, int) and not isinstance(value, bool)


def is_array(value: object) -> bool:
    return isinstance(value, list | tuple)


_TYPE_CHECKS: Mapping[str, Callable[[object], bool]] = MappingProxyType(
    {
        NULL: lambda value: value is None,
        "boolean": lambda value: isinstance(value, bool),
        "integer": is_integer,
        "number": is_number,
        "string": lambda value: isinstance(value, str),
        "array": is_array,
        "object": lambda value: isinstance(value, Mapping),
    }
)


def kind_of(value: object) -> str:
    """说明里用的 JSON 类型名。"""
    return next((name for name, check in _TYPE_CHECKS.items() if check(value)), "unknown")


def type_names(raw: object) -> list[str]:
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, str)]
    return []


def type_matches(kind: str, value: object) -> bool:
    """不认识的类型名不限制。"""
    check = _TYPE_CHECKS.get(kind)
    return check is None or check(value)


def shown(text: object) -> str:
    raw = str(text)
    return raw if len(raw) <= _SHOWN_MAX else raw[: _SHOWN_MAX - 1] + "…"


def json_shown(value: object) -> str:
    return shown(json.dumps(value, ensure_ascii=False, default=str))


def _normalized(value: Any) -> Any:
    """比较相等用：1 和 1.0 算同一个值，true 和 1 不算（json.dumps 写出来不同）。"""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, Mapping):
        return {str(key): _normalized(item) for key, item in value.items()}
    if is_array(value):
        return [_normalized(item) for item in value]
    return value


def canonical(value: Any) -> str:
    """规范化后的 JSON 文本：enum、const、uniqueItems 按它比较。嵌套太深的值当作谁都不等于。"""
    try:
        return json.dumps(_normalized(value), sort_keys=True, ensure_ascii=False, default=str)
    except (RecursionError, ValueError):
        return f"<{id(value)}>"


def escape_token(token: object) -> str:
    """JSON Pointer 的一段（RFC 6901）。"""
    return str(token).replace("~", "~0").replace("/", "~1")


def is_multiple(value: Any, divisor: Any) -> bool:
    """整数直接取模；小数按十进制算，0.3 是 0.1 的倍数。算不出来的（精度不够、无穷）不限制。"""
    if isinstance(value, int) and isinstance(divisor, int):
        return value % divisor == 0
    try:
        return Decimal(repr(value)) % Decimal(repr(divisor)) == 0
    except (ArithmeticError, ValueError):
        return True


# ---------------------------------------------------------------- 一次校验


class Budget:
    """一次校验共用的步数，子校验（anyOf 等）也从这里扣。"""

    def __init__(self) -> None:
        self.left = STEPS_MAX

    @property
    def exhausted(self) -> bool:
        return self.left <= 0

    def spend(self) -> bool:
        self.left -= 1
        return self.left > 0


@dataclass(frozen=True, slots=True)
class At:
    """正在校验的值：取值、在实例里的位置、schema 的深度（$ref 展开也算一层）。"""

    instance: Any
    path: str
    depth: int

    def child(self, instance: Any, token: object) -> At:
        return At(instance, f"{self.path}/{escape_token(token)}", self.depth + 1)

    def deeper(self) -> At:
        return At(self.instance, self.path, self.depth + 1)


class Run:
    """一次校验。问题满 limit 个、或步数用完就停；超过 DEPTH_MAX 层的部分不查。"""

    def __init__(
        self, root: object, checks: Sequence[Check], *, limit: int, budget: Budget
    ) -> None:
        self.root = root
        self.checks = checks
        self.limit = limit
        self.budget = budget
        self.issues: list[SchemaIssue] = []

    def full(self) -> bool:
        return len(self.issues) >= self.limit or self.budget.exhausted

    def add(self, path: str, message: str) -> None:
        # 步数用完以后的结论不可靠（子校验按通过处理了），不再记
        if not self.full():
            self.issues.append(SchemaIssue(path, message))

    def probe(self, schema: object, at: At) -> bool:
        """子结构通不通过（anyOf、oneOf、not、if、contains 用），问题不计入。"""
        child = Run(self.root, self.checks, limit=1, budget=self.budget)
        child.check(schema, at)
        return not child.issues

    def check(self, schema: object, at: At) -> None:
        if self.full() or at.depth > DEPTH_MAX:
            return
        if schema is False:
            self.add(at.path, "不允许这个值")
            return
        if not isinstance(schema, Mapping) or not self.budget.spend():
            return
        for keyword_check in self.checks:
            keyword_check(self, schema, at)
            if self.full():
                return


type Check = Callable[[Run, Mapping[str, Any], At], None]


def _pointer_step(node: object, token: str) -> tuple[bool, object]:
    if isinstance(node, Mapping):
        return (token in node, node.get(token))
    if isinstance(node, list | tuple) and token.isdigit() and int(token) < len(node):
        return (True, node[int(token)])
    return (False, None)


def resolve_ref(root: object, ref: str) -> object | None:
    """只认本文档内的引用：# 和 #/a/b（RFC 6901：先解百分号编码，再还原 ~1、~0）。

    远程地址、相对地址、锚点都返回 None（不限制），不联网去取。
    """
    if ref == "#":
        return root
    if not ref.startswith("#/"):
        return None
    node = root
    for raw in ref[2:].split("/"):
        token = unquote(raw).replace("~1", "/").replace("~0", "~")
        found, node = _pointer_step(node, token)
        if not found:
            return None
    return node
