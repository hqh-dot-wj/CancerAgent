"""操作定义 → 接口字段（docs/design/toolhub-v1.md 第 2.2、3.4–3.7、4.4、9.2 节）。

current_definition、approved_definition 存的是 MCP 原样的字段（title、description、inputSchema、
outputSchema、annotations）。交给模型和画布之前：
- title 依次取 title、annotations.title、操作名；
- description 去掉零宽字符和双向控制字符（3.7），原文留在定义里供复核；
- output_schema 的根不是对象时包一层 {"value": …}（4.4），和工具节点的输出字段规则一致
  （agent 的 dsl/tool_outputs.py：type 是 object，或者没写 type 但有 properties，才算对象）。

复核抽屉（OperationDetailOut）给原文，不做上面的处理。B2 的 describe_bindings 组
OperationDescriptor 时用同一套函数，画布看到的和运行时交给模型的才一致。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from app.toolhub.enums import ReviewStatus, SideEffectSource
from app.toolhub.schemas.common import OperationAnnotationsOut, ToolhubWarning
from app.toolhub.schemas.operations import (
    CatalogOperationOut,
    OperationDefinitionOut,
    OperationDetailOut,
    ToolOperationOut,
)
from app.toolhub.tables import InstalledToolTable, ToolOperationTable

__all__ = [
    "WRAPPED_VALUE_KEY",
    "annotations_of",
    "catalog_out",
    "definition_out",
    "detail_out",
    "display_title",
    "input_schema_of",
    "model_description",
    "output_schema_of",
    "tool_operation_out",
    "warnings_of",
]

WRAPPED_VALUE_KEY = "value"
_OBJECT = "object"
_NULL = "null"
# 零宽字符和双向控制字符：ALM、MVS、ZWSP–RLM、LRE–RLO、WJ–不可见加号、LRI–PDI、BOM
_INVISIBLE = re.compile("[\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
# MCP 的 annotations 字段名 → OperationAnnotationsOut 的字段名
_ANNOTATION_FIELDS = {
    "title": "title",
    "readOnlyHint": "read_only_hint",
    "destructiveHint": "destructive_hint",
    "idempotentHint": "idempotent_hint",
    "openWorldHint": "open_world_hint",
}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _mapping(value: object) -> dict[str, Any] | None:
    return dict(value) if isinstance(value, Mapping) else None


def display_title(definition: Mapping[str, Any], name: str) -> str:
    """title、annotations.title、操作名，取第一个非空的。"""
    annotations = _mapping(definition.get("annotations")) or {}
    for candidate in (definition.get("title"), annotations.get("title")):
        text = _text(candidate)
        if text and text.strip():
            return text.strip()
    return name


def model_description(definition: Mapping[str, Any]) -> str:
    """交给模型和画布的描述：去掉零宽字符和双向控制字符。"""
    return _INVISIBLE.sub("", _text(definition.get("description")) or "")


def input_schema_of(definition: Mapping[str, Any]) -> dict[str, Any]:
    """同步只收根是 object 的 inputSchema（3.4）；缺了按空对象处理。"""
    return _mapping(definition.get("inputSchema")) or {"type": _OBJECT}


def _single_type(schema: Mapping[str, Any]) -> str | None:
    raw = schema.get("type")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        kinds = [item for item in raw if item != _NULL]
        if len(kinds) == 1 and isinstance(kinds[0], str):
            return kinds[0]
    return None


def _object_root(schema: Mapping[str, Any]) -> bool:
    kind = _single_type(schema)
    return kind == _OBJECT or (kind is None and isinstance(schema.get("properties"), Mapping))


def output_schema_of(definition: Mapping[str, Any]) -> dict[str, Any] | None:
    """没声明时为 None；根不是对象时包成 {"value": 原 schema}，结构化结果也照样包（4.4）。"""
    schema = _mapping(definition.get("outputSchema"))
    if not schema:
        return None
    if _object_root(schema):
        return schema
    return {
        "type": _OBJECT,
        "properties": {WRAPPED_VALUE_KEY: schema},
        "required": [WRAPPED_VALUE_KEY],
    }


def annotations_of(definition: Mapping[str, Any]) -> OperationAnnotationsOut | None:
    """字段名转成下划线写法；类型不对的提示当作没写（规范要求把它们当作不可信的提示）。"""
    raw = _mapping(definition.get("annotations"))
    if raw is None:
        return None
    values: dict[str, object] = {}
    for source, target in _ANNOTATION_FIELDS.items():
        value = raw.get(source)
        expected = str if target == "title" else bool
        if isinstance(value, expected):
            values[target] = value
    return OperationAnnotationsOut.model_validate(values)


def definition_out(definition: Mapping[str, Any]) -> OperationDefinitionOut:
    """复核抽屉里的一份定义：描述和 schema 都是原文。"""
    return OperationDefinitionOut(
        title=_text(definition.get("title")),
        description=_text(definition.get("description")),
        input_schema=_mapping(definition.get("inputSchema")) or {},
        output_schema=_mapping(definition.get("outputSchema")),
        annotations=annotations_of(definition),
    )


def warnings_of(row: ToolOperationTable) -> list[ToolhubWarning]:
    """同步记下的提示；认不出的项跳过，不让一条坏数据拖垮整个页签。"""
    items: list[ToolhubWarning] = []
    for raw in row.warnings or []:
        try:
            items.append(ToolhubWarning.model_validate(raw))
        except ValidationError:
            continue
    return items


def tool_operation_out(row: ToolOperationTable, tool: InstalledToolTable) -> ToolOperationOut:
    """可调用的操作：字段取自复核过的定义。"""
    definition = row.approved_definition or row.current_definition
    return ToolOperationOut(
        operation=row.name,
        title=display_title(definition, row.name),
        description=model_description(definition),
        input_schema=input_schema_of(definition),
        output_schema=output_schema_of(definition),
        side_effect=row.side_effect,
        timeout_ms=tool.timeout_ms,
    )


def catalog_out(row: ToolOperationTable, tool: InstalledToolTable) -> CatalogOperationOut:
    """工具详情「操作」页签的一行：字段取自当前定义。"""
    definition = row.current_definition
    return CatalogOperationOut(
        operation=row.name,
        title=display_title(definition, row.name),
        description=model_description(definition),
        input_schema=input_schema_of(definition),
        output_schema=output_schema_of(definition),
        side_effect=row.side_effect,
        timeout_ms=tool.timeout_ms,
        review_status=ReviewStatus(row.review_status),
        enabled=row.enabled,
        side_effect_source=SideEffectSource(row.side_effect_source),
        warnings=warnings_of(row),
    )


def detail_out(row: ToolOperationTable) -> OperationDetailOut:
    approved = row.approved_definition
    return OperationDetailOut(
        operation=row.name,
        review_status=ReviewStatus(row.review_status),
        enabled=row.enabled,
        side_effect=row.side_effect,
        side_effect_source=SideEffectSource(row.side_effect_source),
        warnings=warnings_of(row),
        current_definition=definition_out(row.current_definition),
        current_hash=row.current_hash,
        approved_definition=definition_out(approved) if approved is not None else None,
        approved_hash=row.approved_hash,
        approved_by=row.approved_by,
        approved_at=row.approved_at,
        first_seen_at=row.first_seen_at,
        last_seen_at=row.last_seen_at,
    )
