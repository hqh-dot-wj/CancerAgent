"""结构化输出：按字段声明生成 JSON Schema，在本地校验模型的输出（agent-v1.md 第 16 节）。

网关已经按目标模型的能力净化 response_format（model_hub/catalog/sanitizer.py）：不支持 json_schema
时退回 json_object 或纯文本，并把 schema 写进系统提示词。所以这里总是发 json_schema，不重复降级；
不管走的哪条路，输出都在本地再按声明校验一遍。流式输出不经网关清理围栏，解析前先剥掉 ```json。

schema 按严格模式能接受的写法生成：每个字段都列进 required，可以缺的写成可为 null，
根对象 additionalProperties 为 false。字符串的长度上限不写进 schema（严格模式不一定支持），
写进说明，再在本地校验。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any

from app.agent.dsl import FieldDecl, VarType
from app.core.utils.json_util import loads
from app.model_hub.catalog import extract_clean_json_text
from app.model_hub.domain import ResponseFormatConfig
from app.runtime.engine.context import NodeExecutionError
from app.runtime.enums import RunErrorCode

__all__ = [
    "declared_fields",
    "fields_schema",
    "json_format",
    "parse_json_object",
    "validate_fields",
]

_SCALAR_SCHEMA: Mapping[VarType, str] = MappingProxyType(
    {
        VarType.STRING: "string",
        VarType.NUMBER: "number",
        VarType.BOOLEAN: "boolean",
        VarType.OBJECT: "object",
    }
)
# 节点能用哪些类型由发布校验限定（大模型 6 种、参数提取 5 种）；文件类型模型给不出来，不在这里
_ARRAY_ITEMS: Mapping[VarType, str] = MappingProxyType(
    {
        VarType.ARRAY_STRING: "string",
        VarType.ARRAY_NUMBER: "number",
        VarType.ARRAY_BOOLEAN: "boolean",
        VarType.ARRAY_OBJECT: "object",
    }
)
_NULL = "null"


def _is_number(value: Any) -> bool:
    # bool 是 int 的子类，JSON 里的 true 不算数字
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_string(value: Any) -> bool:
    return isinstance(value, str)


def _is_boolean(value: Any) -> bool:
    return isinstance(value, bool)


def _is_object(value: Any) -> bool:
    return isinstance(value, dict)


def _list_of(check: Callable[[Any], bool]) -> Callable[[Any], bool]:
    def checked(value: Any) -> bool:
        return isinstance(value, list) and all(check(item) for item in value)

    return checked


_CHECKS: Mapping[VarType, Callable[[Any], bool]] = MappingProxyType(
    {
        VarType.STRING: _is_string,
        VarType.NUMBER: _is_number,
        VarType.BOOLEAN: _is_boolean,
        VarType.OBJECT: _is_object,
        VarType.ARRAY_STRING: _list_of(_is_string),
        VarType.ARRAY_NUMBER: _list_of(_is_number),
        VarType.ARRAY_BOOLEAN: _list_of(_is_boolean),
        VarType.ARRAY_OBJECT: _list_of(_is_object),
    }
)


def declared_fields(fields: Sequence[FieldDecl]) -> tuple[FieldDecl, ...]:
    """名字还空着的字段不算（同 declared_outputs）：草稿没填完，发布校验会拦住。"""
    return tuple(item for item in fields if item.name)


def _description(decl: FieldDecl) -> str:
    text = decl.description or decl.label
    if decl.type == VarType.STRING and decl.max_length:
        note = f"不超过 {decl.max_length} 个字符"
        text = f"{text}（{note}）" if text else note
    return text


def _type_schema(var_type: VarType, *, nullable: bool) -> dict[str, Any]:
    items = _ARRAY_ITEMS.get(var_type)
    base = "array" if items is not None else _SCALAR_SCHEMA[var_type]
    schema: dict[str, Any] = {"type": [base, _NULL] if nullable else base}
    if items is not None:
        schema["items"] = {"type": items}
    return schema


def _field_schema(decl: FieldDecl, *, nullable: bool) -> dict[str, Any]:
    schema = _type_schema(decl.type, nullable=nullable)
    description = _description(decl)
    if description:
        schema["description"] = description
    if decl.type == VarType.STRING and decl.options:
        schema["enum"] = [*decl.options, None] if nullable else list(decl.options)
    return schema


def fields_schema(fields: Sequence[FieldDecl], *, all_nullable: bool = False) -> dict[str, Any]:
    """字段声明对应的 JSON Schema。

    all_nullable 为真时必填字段也可以为 null：参数提取找不到就空着，不让模型硬编。
    """
    decls = declared_fields(fields)
    return {
        "type": "object",
        "properties": {
            decl.name: _field_schema(decl, nullable=all_nullable or not decl.required)
            for decl in decls
        },
        "required": [decl.name for decl in decls],
        "additionalProperties": False,
    }


def json_format(schema: dict[str, Any], name: str) -> ResponseFormatConfig:
    return ResponseFormatConfig(kind="json_schema", schema_name=name, json_schema=schema)


def parse_json_object(text: str) -> dict[str, Any]:
    """模型的输出解析成 JSON 对象；先剥掉 ```json 围栏。不是对象时节点失败（OUTPUT_INVALID）。"""
    try:
        data = loads(extract_clean_json_text(text))
    except json.JSONDecodeError as exc:
        raise NodeExecutionError(RunErrorCode.OUTPUT_INVALID, "模型的输出不是合法的 JSON") from exc
    if not isinstance(data, dict):
        raise NodeExecutionError(RunErrorCode.OUTPUT_INVALID, "模型的输出不是 JSON 对象")
    return data


def _field_problem(decl: FieldDecl, value: Any) -> str | None:
    if not _CHECKS[decl.type](value):
        return f"字段 {decl.name} 应为 {decl.type.value}"
    if isinstance(value, str) and decl.options and value not in decl.options:
        return f"字段 {decl.name} 不在可选值里"
    if isinstance(value, str) and decl.max_length and len(value) > decl.max_length:
        return f"字段 {decl.name} 超过 {decl.max_length} 个字符"
    return None


def validate_fields(
    data: Mapping[str, Any], fields: Sequence[FieldDecl], *, all_nullable: bool = False
) -> dict[str, Any]:
    """按声明取出各字段：缺的或 null 记为 None，必填的缺了（all_nullable 为假时）、类型不符、
    不在可选值里、超长都让节点失败（OUTPUT_INVALID）。多出来的键忽略。
    """
    values: dict[str, Any] = {}
    for decl in declared_fields(fields):
        value = data.get(decl.name)
        if value is not None:
            problem = _field_problem(decl, value)
        elif decl.required and not all_nullable:
            problem = f"缺少必填字段 {decl.name}"
        else:
            problem = None
        if problem is not None:
            raise NodeExecutionError(RunErrorCode.OUTPUT_INVALID, problem)
        values[decl.name] = value
    return values
