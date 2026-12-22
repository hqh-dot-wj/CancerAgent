"""条件（docs/design/agent-v1.md 第 2.7 节）：结构化的比较，不求值任何表达式。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

from pydantic import Field, JsonValue

from app.agent.dsl.types import DslModel, Ref, ValueOrRef, VarType, array_of, element_of

CONDITION_ITEMS_MAX = 10


class CompareOp(StrEnum):
    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GE = "ge"
    LT = "lt"
    LE = "le"
    CONTAINS = "contains"
    NOT_CONTAINS = "not_contains"
    STARTS_WITH = "starts_with"
    ENDS_WITH = "ends_with"
    IN = "in"
    NOT_IN = "not_in"
    EMPTY = "empty"
    NOT_EMPTY = "not_empty"
    IS_TRUE = "is_true"
    IS_FALSE = "is_false"


# 没有右边的运算符
UNARY_OPS = frozenset({CompareOp.EMPTY, CompareOp.NOT_EMPTY, CompareOp.IS_TRUE, CompareOp.IS_FALSE})
# 右边是左边类型的数组
MEMBERSHIP_OPS = frozenset({CompareOp.IN, CompareOp.NOT_IN})

_EMPTINESS = (CompareOp.EMPTY, CompareOp.NOT_EMPTY)
_SCALAR_ARRAY = (CompareOp.CONTAINS, CompareOp.NOT_CONTAINS, *_EMPTINESS)

# 左边的类型能用哪些运算符；顺序同设计文档的表，前端下拉框也按这个顺序
OPERATORS_BY_TYPE: Mapping[VarType, tuple[CompareOp, ...]] = MappingProxyType(
    {
        VarType.STRING: (
            CompareOp.EQ,
            CompareOp.NE,
            CompareOp.CONTAINS,
            CompareOp.NOT_CONTAINS,
            CompareOp.STARTS_WITH,
            CompareOp.ENDS_WITH,
            CompareOp.IN,
            CompareOp.NOT_IN,
            *_EMPTINESS,
        ),
        VarType.NUMBER: (
            CompareOp.EQ,
            CompareOp.NE,
            CompareOp.GT,
            CompareOp.GE,
            CompareOp.LT,
            CompareOp.LE,
            *_EMPTINESS,
        ),
        VarType.BOOLEAN: (CompareOp.IS_TRUE, CompareOp.IS_FALSE, *_EMPTINESS),
        VarType.ARRAY_STRING: _SCALAR_ARRAY,
        VarType.ARRAY_NUMBER: _SCALAR_ARRAY,
        VarType.ARRAY_BOOLEAN: _SCALAR_ARRAY,
        VarType.OBJECT: _EMPTINESS,
        VarType.FILE: _EMPTINESS,
        VarType.ARRAY_OBJECT: _EMPTINESS,
        VarType.ARRAY_FILE: _EMPTINESS,
    }
)

ConditionLogic = Literal["and", "or"]


class ConditionItem(DslModel):
    """一条比较。正在编辑的行可能还没选左边或运算符，发布校验报 FIELD_REQUIRED。"""

    left: Ref | None = None
    op: CompareOp | None = None
    right: ValueOrRef | None = Field(default=None, description="一元运算符没有右边")


class Condition(DslModel):
    """一组比较，用 and 或 or 连接，不支持嵌套分组。"""

    logic: ConditionLogic = "and"
    items: list[ConditionItem] = Field(default_factory=list, max_length=CONDITION_ITEMS_MAX)


# ---------------------------------------------------------------- 辅助函数
# 引用校验、运行时的条件判断和前端的条件编辑器按同一套规则；
# 对照表见 docs/api/dsl-fixtures/operators.json


def takes_right(op: CompareOp) -> bool:
    """运算符有没有右边：empty、not_empty、is_true、is_false 没有。"""
    return op not in UNARY_OPS


def operator_applies(op: CompareOp, left: VarType) -> bool:
    """运算符能不能用于这种类型的左边。"""
    return op in OPERATORS_BY_TYPE[left]


def right_type(op: CompareOp, left: VarType) -> VarType | None:
    """右边应是什么类型；没有右边、或运算符不适用于左边的类型时返回 None。

    in、not_in 的右边是左边类型的数组；左边是数组时，contains、not_contains 的右边是元素类型；
    其余和左边相同。
    """
    if not takes_right(op) or not operator_applies(op, left):
        return None
    if op in MEMBERSHIP_OPS:
        return array_of(left)
    element = element_of(left)
    return left if element is None else element


def _is_number(value: JsonValue) -> bool:
    # JSON 里 true、false 不是数字，Python 里 bool 却是 int 的子类
    return isinstance(value, int | float) and not isinstance(value, bool)


_SCALAR_MATCHES: Mapping[VarType, Callable[[JsonValue], bool]] = MappingProxyType(
    {
        VarType.STRING: lambda value: isinstance(value, str),
        VarType.NUMBER: _is_number,
        VarType.BOOLEAN: lambda value: isinstance(value, bool),
        VarType.OBJECT: lambda value: isinstance(value, dict),
        VarType.FILE: lambda value: isinstance(value, dict),
    }
)


def const_matches(value: JsonValue, var_type: VarType) -> bool:
    """常量是否符合类型：条件的右边、变量赋值的值、字段和会话变量的默认值都用它查。

    null 表示没有值，符合任何类型；该不该允许 null 由调用方判断。数组里的元素不能是 null。
    """
    if value is None:
        return True
    element = element_of(var_type)
    if element is None:
        return _SCALAR_MATCHES[var_type](value)
    matches = _SCALAR_MATCHES[element]
    return isinstance(value, list) and all(item is not None and matches(item) for item in value)
