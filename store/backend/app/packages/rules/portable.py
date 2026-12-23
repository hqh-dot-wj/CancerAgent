"""清单里内嵌的 JSON Schema：操作的 inputSchema、outputSchema 和包的 config。

规则和平台后台编写的函数工具相同（docs/design/executor-v1.md 10.3、10.4），照抄
app/toolhub/admin/function_schema.py：那边改了这里跟着改，平台的测试比对两边的结论。

- inputSchema、outputSchema 只用可移植子集：根是 type: object（inputSchema 的根还要写
  additionalProperties: false）；每个属性都写 type，取六种之一；只能用列出的关键字；嵌套不超过
  3 层，属性一共不超过 50 个；
- config：根是 object，每项是 string、number、integer、boolean 之一；x-secret: true 的是密钥，只能是
  string，不能有 default；名字转成大写后不能和沙箱的基础变量重名。

比函数工具多一条：属性名和 enum、default 里的字符串会给模型和管理员看，不能有不可见字符。title、
description 由仓库的检查器查；别的能写字符串的关键字（const、examples 等）本来就不能用。

每处问题用 report(位置, 说明) 报，位置是 JSON Pointer。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from .strict_json import strings_in
from .structure import pointer
from .text import LINE_CHARS, hidden_problem

type Report = Callable[[str, str], None]

CTX_PARAMETER = "ctx"  # 保留的参数名，运行时传配置和密钥用
SCHEMA_DEPTH_MAX = 3
SCHEMA_PROPERTIES_MAX = 50
OBJECT = "object"
PORTABLE_TYPES = ("string", "integer", "number", "boolean", "array", OBJECT)
FORBIDDEN_KEYWORDS = frozenset(
    {"$ref", "$defs", "definitions", "oneOf", "anyOf", "allOf", "not", "if", "then", "else"}
    | {"patternProperties"}
)
# 关键字 → 能用在哪些类型上；为空的哪种类型都能用
PORTABLE_KEYWORDS: Mapping[str, frozenset[str]] = {
    "type": frozenset(),
    "description": frozenset(),
    "enum": frozenset(),
    "default": frozenset(),
    "items": frozenset({"array"}),
    "maxItems": frozenset({"array"}),
    "properties": frozenset({OBJECT}),
    "required": frozenset({OBJECT}),
    "additionalProperties": frozenset({OBJECT}),
    "minimum": frozenset({"integer", "number"}),
    "maximum": frozenset({"integer", "number"}),
    "minLength": frozenset({"string"}),
    "maxLength": frozenset({"string"}),
}

SENSITIVE_KEYWORD = "x-secret"
CONFIG_ITEMS_MAX = 20
CONFIG_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
CONFIG_TYPES = ("string", "number", "integer", "boolean")
CONFIG_ROOT_KEYWORDS = frozenset({"type", "properties", "required", "title", "description"})
CONFIG_ITEM_KEYWORDS = frozenset({"type", "title", "description", "default", SENSITIVE_KEYWORD})
_CONFIG_NAME = re.compile(CONFIG_NAME_PATTERN)
# 沙箱的基础变量：配置项名转成大写，就是它在沙箱里的环境变量名。AGENTPKG_ 开头的是运行器给技能脚本的
RESERVED_ENV_NAMES = frozenset(
    {"HOME", "PATH", "TMPDIR", "LANG", "LC_ALL", "GLIBC_TUNABLES"}
    | {"HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY"}
    | {"OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"}
)
RESERVED_ENV_PREFIXES = ("PYTHON", "LD_", "AGENTPKG_")
_TYPES_TEXT = "、".join(PORTABLE_TYPES)


# ---------------------------------------------------------------- 取值的类型


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_integer(value: object) -> bool:
    """JSON Schema 的 integer：1.0 也算。"""
    return value.is_integer() if isinstance(value, float) else _is_number(value)


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


_TYPE_CHECKS: Mapping[str, Callable[[object], bool]] = {
    "string": lambda value: isinstance(value, str),
    "integer": _is_integer,
    "number": _is_number,
    "boolean": lambda value: isinstance(value, bool),
    "array": lambda value: isinstance(value, list),
    OBJECT: lambda value: isinstance(value, dict),
}


# ---------------------------------------------------------------- 可移植子集


def check_input_schema(schema: Mapping[str, Any], path: str, report: Report) -> None:
    _check_portable(schema, path, report, closed=True)
    properties = schema.get("properties")
    if isinstance(properties, dict) and CTX_PARAMETER in properties:
        where = f"{path}{pointer('properties', CTX_PARAMETER)}"
        report(where, f"{CTX_PARAMETER} 是保留的参数名")


def check_output_schema(schema: Mapping[str, Any], path: str, report: Report) -> None:
    _check_portable(schema, path, report, closed=False)


def _check_portable(schema: Mapping[str, Any], path: str, report: Report, *, closed: bool) -> None:
    if schema.get("type") != OBJECT:
        report(f"{path}/type", "根要是 object")
        return
    walk = _PortableWalk(report)
    walk.node(schema, path, 0)
    if closed and schema.get("additionalProperties") is not False:
        report(f"{path}/additionalProperties", "根要写 additionalProperties: false")
    if walk.properties > SCHEMA_PROPERTIES_MAX:
        report(path, f"属性一共 {walk.properties} 个，最多 {SCHEMA_PROPERTIES_MAX} 个")


class _PortableWalk:
    """深度优先走一遍 schema，顺便数属性的个数。"""

    def __init__(self, report: Report) -> None:
        self.report = report
        self.properties = 0

    def node(self, schema: object, path: str, depth: int) -> None:
        if not isinstance(schema, dict):
            self.report(path, "要是一个对象")
            return
        if depth > SCHEMA_DEPTH_MAX:
            self.report(path, f"嵌套超过 {SCHEMA_DEPTH_MAX} 层")
            return
        kind = self.kind(schema, path)
        self.keywords(schema, path, kind)
        if kind == OBJECT:
            self.object_node(schema, path, depth)
        elif kind == "array" and "items" in schema:
            self.node(schema["items"], f"{path}/items", depth + 1)
        self.values(schema, path, kind)

    def kind(self, schema: Mapping[str, Any], path: str) -> str | None:
        raw = schema.get("type")
        if isinstance(raw, str) and raw in PORTABLE_TYPES:
            return raw
        self.report(f"{path}/type", f"要写 type，取 {_TYPES_TEXT} 之一")
        return None

    def keywords(self, schema: Mapping[str, Any], path: str, kind: str | None) -> None:
        for key in schema:
            where = f"{path}{pointer(key)}"
            kinds = PORTABLE_KEYWORDS.get(key)
            if key in FORBIDDEN_KEYWORDS:
                self.report(where, f"不能用 {key}")
            elif kinds is None:
                self.report(where, f"{key} 不在可移植子集里")
            elif kinds and kind is not None and kind not in kinds:
                self.report(where, f"{key} 不能用在 {kind} 上")
        if "description" in schema and not isinstance(schema["description"], str):
            self.report(f"{path}/description", "要是字符串")

    def object_node(self, schema: Mapping[str, Any], path: str, depth: int) -> None:
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            self.report(f"{path}/properties", "要是一个对象")
            properties = {}
        self.properties += len(properties)
        for name, child in properties.items():
            where = f"{path}/properties{pointer(name)}"
            _check_visible(name, where, self.report)
            self.node(child, where, depth + 1)
        _check_required(schema, properties, path, self.report)
        if schema.get("additionalProperties", False) is not False:
            self.report(f"{path}/additionalProperties", "只能写 false")

    def values(self, schema: Mapping[str, Any], path: str, kind: str | None) -> None:
        if "enum" in schema:
            self.enum(schema["enum"], f"{path}/enum", kind)
        if "default" in schema:
            _check_value(schema["default"], kind, f"{path}/default", self.report)
        self.bounds(schema, path, ("minimum", "maximum"), _is_number)
        self.bounds(schema, path, ("minLength", "maxLength"), _is_count)
        if "maxItems" in schema and not _is_count(schema["maxItems"]):
            self.report(f"{path}/maxItems", "要是不小于 0 的整数")

    def enum(self, raw: object, path: str, kind: str | None) -> None:
        if not isinstance(raw, list) or not raw:
            self.report(path, "要是非空数组")
            return
        for index, value in enumerate(raw):
            _check_value(value, kind, f"{path}/{index}", self.report)

    def bounds(
        self,
        schema: Mapping[str, Any],
        path: str,
        names: tuple[str, str],
        check: Callable[[object], bool],
    ) -> None:
        low, high = names
        for name in names:
            if name in schema and not check(schema[name]):
                self.report(f"{path}/{name}", "取值不合规")
        both = all(name in schema and check(schema[name]) for name in names)
        if both and schema[low] > schema[high]:
            self.report(f"{path}/{low}", f"不能大于 {high}")


def _matches(kind: str | None, value: object) -> bool:
    """没写对 type 的已经报过，这里不再报。"""
    return kind is None or _TYPE_CHECKS[kind](value)


def _check_value(value: object, kind: str | None, path: str, report: Report) -> None:
    """enum 的一项，或者 default。"""
    if not _matches(kind, value):
        report(path, f"要是 {kind}")
    _check_visible(value, path, report, allowed=LINE_CHARS)


def _check_visible(value: object, path: str, report: Report, *, allowed: str = "") -> None:
    """值里面的全部字符串，包括嵌套的键。"""
    problem = hidden_problem("".join(strings_in(value)), allowed=allowed)
    if problem is not None:
        report(path, problem)


def _check_required(
    schema: Mapping[str, Any], properties: Mapping[str, Any], path: str, report: Report
) -> None:
    """required 是不重复的字符串数组，每项都在 properties 里。"""
    raw = schema.get("required", [])
    where = f"{path}/required"
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        report(where, "要是字符串数组")
        return
    if len(set(raw)) != len(raw):
        report(where, "有重复的项")
    for index, name in enumerate(raw):
        if name not in properties:
            report(f"{where}/{index}", f"properties 里没有 {name}")


# ---------------------------------------------------------------- config


def is_secret_item(item: object) -> bool:
    return isinstance(item, dict) and item.get(SENSITIVE_KEYWORD) is True


def check_config(schema: Mapping[str, Any], path: str, report: Report) -> None:
    for key in schema:
        if key not in CONFIG_ROOT_KEYWORDS:
            report(f"{path}{pointer(key)}", f"{key} 不能用在 config 的根上")
    if schema.get("type") != OBJECT:
        report(f"{path}/type", "根要是 object")
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        report(f"{path}/properties", "要是一个对象")
        return
    if len(properties) > CONFIG_ITEMS_MAX:
        report(f"{path}/properties", f"最多 {CONFIG_ITEMS_MAX} 项")
    for name, item in properties.items():
        where = f"{path}/properties{pointer(name)}"
        _check_config_name(name, where, report)
        if isinstance(item, dict):
            _check_config_item(item, where, report)
        else:
            report(where, "要是一个对象")
    _check_required(schema, properties, path, report)


def _check_config_name(name: str, path: str, report: Report) -> None:
    upper = name.upper()
    if _CONFIG_NAME.fullmatch(name) is None:
        report(path, f"配置项名要符合 {CONFIG_NAME_PATTERN}")
    elif upper in RESERVED_ENV_NAMES or upper.startswith(RESERVED_ENV_PREFIXES):
        report(path, f"转成大写后是 {upper}，和沙箱的基础变量重名")


def _check_config_item(item: Mapping[str, Any], path: str, report: Report) -> None:
    for key in item:
        if key not in CONFIG_ITEM_KEYWORDS:
            report(f"{path}{pointer(key)}", f"{key} 不能用在配置项上")
    for key in ("title", "description"):
        if key in item and not isinstance(item[key], str):
            report(f"{path}/{key}", "要是字符串")
    kind = item.get("type")
    if kind not in CONFIG_TYPES:
        report(f"{path}/type", f"只能是 {'、'.join(CONFIG_TYPES)} 之一")
        return
    secret = item.get(SENSITIVE_KEYWORD, False)
    if not isinstance(secret, bool):
        report(f"{path}/{SENSITIVE_KEYWORD}", "要是 true 或 false")
    elif secret:
        _check_secret_item(item, path, report)
    if "default" in item and not secret:
        _check_value(item["default"], kind, f"{path}/default", report)


def _check_secret_item(item: Mapping[str, Any], path: str, report: Report) -> None:
    if item.get("type") != "string":
        report(f"{path}/type", "密钥只能是 string")
    if "default" in item:
        report(f"{path}/default", "密钥不能有默认值")
