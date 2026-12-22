"""操作的输出结构 → 工具节点的输出字段（docs/design/agent-v1.md 第 3.3 节）。

画布选操作时按这套规则算出 output_fields 存进节点配置，发布校验按当前的已复核定义再算一遍核对，
对不上报 TOOL_OUTPUTS_CHANGED。前后端一致靠 docs/api/dsl-fixtures/tool-output-fields.json 的样例。

1. 根是对象（type 是 object，或者没写 type 但有 properties）时，按出现顺序取 properties 的顶层字段；
   根不是对象时，结构化内容会包成 {"value": …}，只有一个字段 value，类型按根推。
2. 字段名转成输出名：驼峰处断开（orderId → order_id，HTTPStatus → http_status），
   [A-Za-z0-9_] 以外的字符换成 _，连续的 _ 合成一个，去掉首尾的 _，转小写。
   转出来不以字母开头、超过 64 位、是 text 或 json、和前面的字段重名，或者原名超过 128 位的，跳过。
3. 类型：string → string；integer、number → number；boolean → boolean；object → object；
   array 看 items，是这四种之一时为对应的数组类型，否则跳过。
   type 写成数组时去掉 null 后只剩一种才算；没写 type、用 $ref、anyOf、oneOf 的都跳过，不跟随引用。
4. 最多 64 个字段，多的不算。跳过的字段仍在 json 输出里。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from app.agent.dsl.nodes.tool import (
    OPERATION_NAME_MAX_LENGTH,
    TOOL_OUTPUT_FIELDS_MAX,
    TOOL_RESERVED_OUTPUT_NAMES,
    TOOL_WRAPPED_VALUE_KEY,
    ToolOutputField,
)
from app.agent.dsl.types import NAME_RE, VarType, array_of

__all__ = ["output_fields_of", "output_name", "var_type_of"]

_UPPER_RUN = re.compile(r"([A-Z]+)([A-Z][a-z])")
_LOWER_UPPER = re.compile(r"([a-z0-9])([A-Z])")
_NON_WORD = re.compile(r"[^A-Za-z0-9_]+")
_UNDERSCORES = re.compile(r"_+")
_NULL = "null"
_SCALAR_TYPES: Mapping[str, VarType] = MappingProxyType(
    {
        "string": VarType.STRING,
        "integer": VarType.NUMBER,
        "number": VarType.NUMBER,
        "boolean": VarType.BOOLEAN,
        "object": VarType.OBJECT,
    }
)


def output_name(key: str) -> str | None:
    """结构化内容里的字段名对应的输出名；不能用时为 None。"""
    if len(key) > OPERATION_NAME_MAX_LENGTH:
        return None
    name = _LOWER_UPPER.sub(r"\1_\2", _UPPER_RUN.sub(r"\1_\2", key))
    name = _UNDERSCORES.sub("_", _NON_WORD.sub("_", name)).strip("_").lower()
    if not NAME_RE.fullmatch(name) or name in TOOL_RESERVED_OUTPUT_NAMES:
        return None
    return name


def _single_type(schema: Mapping[str, Any]) -> str | None:
    """schema 的 type：写成数组时去掉 null 后只剩一种才算。"""
    raw = schema.get("type")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        kinds = [item for item in raw if item != _NULL]
        if len(kinds) == 1 and isinstance(kinds[0], str):
            return kinds[0]
    return None


def var_type_of(schema: object) -> VarType | None:
    """一个字段的 schema 对应的变量类型；推不出来时为 None。"""
    if not isinstance(schema, Mapping):
        return None
    kind = _single_type(schema)
    if kind == "array":
        element = var_type_of(schema.get("items"))
        return array_of(element) if element is not None else None
    return _SCALAR_TYPES.get(kind) if kind is not None else None


def _object_root(schema: Mapping[str, Any]) -> bool:
    kind = _single_type(schema)
    return kind == "object" or (kind is None and isinstance(schema.get("properties"), Mapping))


def _property_fields(properties: Mapping[str, Any]) -> tuple[ToolOutputField, ...]:
    fields: list[ToolOutputField] = []
    seen: set[str] = set()
    for key, schema in properties.items():
        name = output_name(key) if isinstance(key, str) else None
        var_type = var_type_of(schema)
        if name is None or var_type is None or name in seen:
            continue
        seen.add(name)
        fields.append(ToolOutputField(name=name, key=key, type=var_type))
        if len(fields) == TOOL_OUTPUT_FIELDS_MAX:
            break
    return tuple(fields)


def output_fields_of(output_schema: Mapping[str, Any] | None) -> tuple[ToolOutputField, ...]:
    """操作声明的输出结构对应的输出字段，顺序同 properties；没有输出结构时为空。"""
    if not output_schema:
        return ()
    if not _object_root(output_schema):
        var_type = var_type_of(output_schema)
        if var_type is None:
            return ()
        key = TOOL_WRAPPED_VALUE_KEY
        return (ToolOutputField(name=key, key=key, type=var_type),)
    properties = output_schema.get("properties")
    return _property_fields(properties) if isinstance(properties, Mapping) else ()
