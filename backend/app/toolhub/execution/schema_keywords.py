"""JSON Schema 里对象、数组、字符串、数字的关键字（说明见 app/toolhub/execution/schemas.py）。

pattern、patternProperties、format 不查；有 patternProperties 时 additionalProperties 也不查：
不跑正则就不知道哪些键算「额外的」。draft-04 布尔写法的 exclusiveMinimum 不认，只按 minimum 查。
"""

from __future__ import annotations

import operator
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from app.toolhub.execution.schema_run import (
    At,
    Check,
    Run,
    canonical,
    is_array,
    is_integer,
    is_multiple,
    is_number,
    shown,
)

__all__ = ["check_array", "check_number", "check_object", "check_string"]

_DEPENDENCY_KEYWORDS = ("dependentRequired", "dependentSchemas", "dependencies")


@dataclass(frozen=True, slots=True)
class _SizeRule:
    low: str
    high: str
    unit: str


_OBJECT_SIZE = _SizeRule("minProperties", "maxProperties", "个字段")
_ARRAY_SIZE = _SizeRule("minItems", "maxItems", "项")
_STRING_SIZE = _SizeRule("minLength", "maxLength", "个字符")


def _check_size(run: Run, schema: Mapping[str, Any], at: At, *, rule: _SizeRule, size: int) -> None:
    low, high = schema.get(rule.low), schema.get(rule.high)
    if is_integer(low) and size < low:
        run.add(at.path, f"至少要有 {int(low)} {rule.unit}")
    if is_integer(high) and size > high:
        run.add(at.path, f"最多只能有 {int(high)} {rule.unit}")


# ---------------------------------------------------------------- 对象


def _properties(schema: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = schema.get("properties")
    return raw if isinstance(raw, Mapping) else {}


def _check_required(run: Run, schema: Mapping[str, Any], at: At) -> None:
    required = schema.get("required")
    if not isinstance(required, list):
        return
    for name in required:
        if isinstance(name, str) and name not in at.instance:
            run.add(at.path, f"缺少必填字段 {shown(name)}")


def _check_properties(run: Run, schema: Mapping[str, Any], at: At) -> None:
    for key, sub in _properties(schema).items():
        if key in at.instance:
            run.check(sub, at.child(at.instance[key], key))


def _check_additional(run: Run, schema: Mapping[str, Any], at: At) -> None:
    extra = schema.get("additionalProperties")
    if extra is None or extra is True or schema.get("patternProperties"):
        return
    known = _properties(schema)
    for key in at.instance:
        if key in known:
            continue
        if extra is False:
            run.add(at.path, f"不允许的字段 {shown(key)}")
        else:
            run.check(extra, at.child(at.instance[key], key))


def _check_property_names(run: Run, schema: Mapping[str, Any], at: At) -> None:
    names = schema.get("propertyNames")
    if names is None or names is True:
        return
    for key in at.instance:
        run.check(names, at.child(key, key))


def _apply_dependency(run: Run, at: At, trigger: str, rule: object) -> None:
    """dependentRequired（字段名的数组）或 dependentSchemas（schema）；dependencies 两种都可能。"""
    if isinstance(rule, list):
        missing = [name for name in rule if isinstance(name, str) and name not in at.instance]
        for name in missing:
            run.add(at.path, f"有 {shown(trigger)} 时必须有 {shown(name)}")
    elif isinstance(rule, Mapping | bool):
        run.check(rule, at.deeper())


def _check_dependencies(run: Run, schema: Mapping[str, Any], at: At) -> None:
    for keyword in _DEPENDENCY_KEYWORDS:
        rules = schema.get(keyword)
        if not isinstance(rules, Mapping):
            continue
        for trigger, rule in rules.items():
            if trigger in at.instance:
                _apply_dependency(run, at, str(trigger), rule)


_OBJECT_CHECKS: tuple[Check, ...] = (
    _check_required,
    _check_properties,
    _check_additional,
    _check_property_names,
    _check_dependencies,
)


def check_object(run: Run, schema: Mapping[str, Any], at: At) -> None:
    if not isinstance(at.instance, Mapping):
        return
    for check in _OBJECT_CHECKS:
        check(run, schema, at)
    _check_size(run, schema, at, rule=_OBJECT_SIZE, size=len(at.instance))


# ---------------------------------------------------------------- 数组


def _item_schemas(schema: Mapping[str, Any]) -> tuple[list[object], object | None]:
    """(按位置的 schema, 其余各项的 schema)：2020-12 的 prefixItems + items，
    或 draft-07 的数组形式 items + additionalItems。"""
    prefix = schema.get("prefixItems")
    if isinstance(prefix, list):
        return prefix, schema.get("items")
    items = schema.get("items")
    if isinstance(items, list):
        return items, schema.get("additionalItems")
    return [], items


def _check_items(run: Run, schema: Mapping[str, Any], at: At) -> None:
    prefix, rest = _item_schemas(schema)
    for index, item in enumerate(at.instance):
        sub = prefix[index] if index < len(prefix) else rest
        if sub is not None:
            run.check(sub, at.child(item, index))


def _check_contains(run: Run, schema: Mapping[str, Any], at: At) -> None:
    wanted = schema.get("contains")
    if wanted is None:
        return
    items = enumerate(at.instance)
    matched = sum(1 for index, item in items if run.probe(wanted, at.child(item, index)))
    low, high = schema.get("minContains", 1), schema.get("maxContains")
    if is_integer(low) and matched < low:
        run.add(at.path, f"至少要有 {int(low)} 项符合 contains 的要求")
    if is_integer(high) and matched > high:
        run.add(at.path, f"最多只能有 {int(high)} 项符合 contains 的要求")


def _check_unique(run: Run, schema: Mapping[str, Any], at: At) -> None:
    if schema.get("uniqueItems") is not True:
        return
    keys = [canonical(item) for item in at.instance]
    if len(set(keys)) != len(keys):
        run.add(at.path, "不能有重复的项")


def check_array(run: Run, schema: Mapping[str, Any], at: At) -> None:
    if not is_array(at.instance):
        return
    _check_items(run, schema, at)
    _check_contains(run, schema, at)
    _check_size(run, schema, at, rule=_ARRAY_SIZE, size=len(at.instance))
    _check_unique(run, schema, at)


# ---------------------------------------------------------------- 字符串、数字


def check_string(run: Run, schema: Mapping[str, Any], at: At) -> None:
    """长度按码点算；pattern、format 不查。"""
    if isinstance(at.instance, str):
        _check_size(run, schema, at, rule=_STRING_SIZE, size=len(at.instance))


# (关键字, 不通过的条件, 说明)
_BOUNDS: tuple[tuple[str, Callable[[Any, Any], bool], str], ...] = (
    ("minimum", operator.lt, "不能小于 {}"),
    ("maximum", operator.gt, "不能大于 {}"),
    ("exclusiveMinimum", operator.le, "必须大于 {}"),
    ("exclusiveMaximum", operator.ge, "必须小于 {}"),
)


def check_number(run: Run, schema: Mapping[str, Any], at: At) -> None:
    value = at.instance
    if not is_number(value):
        return
    for keyword, failed, template in _BOUNDS:
        limit = schema.get(keyword)
        if is_number(limit) and failed(value, limit):
            run.add(at.path, template.format(limit))
    divisor = schema.get("multipleOf")
    if is_number(divisor) and divisor > 0 and not is_multiple(value, divisor):
        run.add(at.path, f"必须是 {divisor} 的倍数")
