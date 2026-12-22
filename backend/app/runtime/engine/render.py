"""模板渲染与条件判断（docs/design/agent-v1.md 第 2.6、2.7 节）。

只做占位替换和结构化比较，不求值任何表达式（ADR-18）。模板的切分用 app.agent.dsl.template，
和发布校验认的是同一套占位符。

条件里左右两边的类型由发布校验静态保证，这里按运行时的值分派：左边是 null（被跳过的节点、
没提取到的参数）按「为空」算；否定的运算符（ne、not_contains、not_in、not_empty）一律是
对应肯定运算符的取反，所以 null 的 ne、not_contains 为真。类型对不上时肯定运算符为假，不抛错。
"""

from __future__ import annotations

import json
import operator
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from typing import Any

from app.agent.dsl import UNARY_OPS, CompareOp, Condition, ConditionItem, ValueOrRef
from app.agent.dsl.template import RefSegment, TextSegment, parse_template, template_refs
from app.runtime.engine.pool import is_number

__all__ = [
    "RENDER_MAX_CHARS",
    "Rendered",
    "Segment",
    "evaluate_condition",
    "evaluate_item",
    "render_segments",
    "render_template",
    "render_value",
    "segments_text",
    "template_refs",
    "template_segments",
]

# 渲染结果的上限，超出部分截断，并在步骤里记一条警告
RENDER_MAX_CHARS = 200_000
# 同一张图里的模板会被反复渲染（每次运行、每个回复节点），切分结果按原文缓存
TEMPLATE_CACHE_SIZE = 1024

type Segment = TextSegment | RefSegment
# 取变量的值：(命名空间, 名字) → 值，取不到为 None
Lookup = Callable[[str, str], Any]
Resolve = Callable[[ValueOrRef], Any]


@dataclass(frozen=True, slots=True)
class Rendered:
    text: str
    truncated: bool = False


def render_value(value: Any) -> str:
    """第 2.6 节的替换规则：字符串原样，null 为空串，其余按紧凑 JSON（不转义中文）。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@lru_cache(maxsize=TEMPLATE_CACHE_SIZE)
def template_segments(text: str) -> tuple[Segment, ...]:
    return parse_template(text)


def segments_text(segments: Sequence[Segment]) -> str:
    """把切好的段拼回模板原文：执行计划在 S.text 处切开回复节点的模板时用。"""
    return "".join(
        segment.text if isinstance(segment, TextSegment) else segment.raw for segment in segments
    )


def render_segments(segments: Sequence[Segment], lookup: Lookup) -> Rendered:
    parts: list[str] = []
    length = 0
    for segment in segments:
        if isinstance(segment, TextSegment):
            piece = segment.text
        else:
            piece = render_value(lookup(segment.namespace, segment.name))
        parts.append(piece)
        length += len(piece)
        if length > RENDER_MAX_CHARS:
            break
    text = "".join(parts)
    if len(text) > RENDER_MAX_CHARS:
        return Rendered(text[:RENDER_MAX_CHARS], truncated=True)
    return Rendered(text)


def render_template(text: str, lookup: Lookup) -> Rendered:
    return render_segments(template_segments(text), lookup)


# ---------------------------------------------------------------- 条件


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _equal(left: Any, right: Any) -> bool:
    """JSON 意义上的相等：字符串先做 NFC，布尔和数字不互相等于。"""
    if isinstance(left, str) and isinstance(right, str):
        return _nfc(left) == _nfc(right)
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    return bool(left == right)


def _ordered(compare: Callable[[Any, Any], bool]) -> Callable[[Any, Any], bool]:
    def check(left: Any, right: Any) -> bool:
        return is_number(left) and is_number(right) and compare(left, right)

    return check


def _contains(left: Any, right: Any) -> bool:
    """字符串是子串匹配；数组是元素匹配，右边是元素类型。"""
    if isinstance(left, str):
        return isinstance(right, str) and _nfc(right) in _nfc(left)
    if isinstance(left, list):
        return any(_equal(item, right) for item in left)
    return False


def _starts_with(left: Any, right: Any) -> bool:
    return isinstance(left, str) and isinstance(right, str) and _nfc(left).startswith(_nfc(right))


def _ends_with(left: Any, right: Any) -> bool:
    return isinstance(left, str) and isinstance(right, str) and _nfc(left).endswith(_nfc(right))


def _member(left: Any, right: Any) -> bool:
    """in：右边是左边类型的数组。"""
    return isinstance(right, list) and any(_equal(left, item) for item in right)


def _empty(left: Any, right: Any) -> bool:
    return left is None or (isinstance(left, str | list | dict) and not left)


_PREDICATES: Mapping[CompareOp, Callable[[Any, Any], bool]] = MappingProxyType(
    {
        CompareOp.EQ: _equal,
        CompareOp.GT: _ordered(operator.gt),
        CompareOp.GE: _ordered(operator.ge),
        CompareOp.LT: _ordered(operator.lt),
        CompareOp.LE: _ordered(operator.le),
        CompareOp.CONTAINS: _contains,
        CompareOp.STARTS_WITH: _starts_with,
        CompareOp.ENDS_WITH: _ends_with,
        CompareOp.IN: _member,
        CompareOp.EMPTY: _empty,
        CompareOp.IS_TRUE: lambda left, right: left is True,
        CompareOp.IS_FALSE: lambda left, right: left is False,
    }
)
# 否定的运算符：取对应肯定运算符的反
_NEGATIONS: Mapping[CompareOp, CompareOp] = MappingProxyType(
    {
        CompareOp.NE: CompareOp.EQ,
        CompareOp.NOT_CONTAINS: CompareOp.CONTAINS,
        CompareOp.NOT_IN: CompareOp.IN,
        CompareOp.NOT_EMPTY: CompareOp.EMPTY,
    }
)


def evaluate_item(item: ConditionItem, resolve: Resolve) -> bool:
    """一条比较。没填完的行（缺左边或运算符）不成立：发布校验本该拦下。"""
    if item.left is None or item.op is None:
        return False
    left = resolve(item.left)
    right = None if item.op in UNARY_OPS or item.right is None else resolve(item.right)
    negated = _NEGATIONS.get(item.op)
    if negated is not None:
        return not _PREDICATES[negated](left, right)
    return _PREDICATES[item.op](left, right)


def evaluate_condition(condition: Condition, resolve: Resolve) -> bool:
    """and 要每条都成立，or 有一条成立即可；没有比较的条件不成立。"""
    if not condition.items:
        return False
    checks = (evaluate_item(item, resolve) for item in condition.items)
    return all(checks) if condition.logic == "and" else any(checks)
