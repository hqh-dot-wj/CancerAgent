"""结构化输出：按字段声明生成 schema，本地校验模型的输出（docs/design/agent-v1.md 第 16 节）。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import FieldDecl, VarType
from app.runtime.engine.context import NodeExecutionError
from app.runtime.enums import RunErrorCode
from app.runtime.harness.structured import (
    fields_schema,
    json_format,
    parse_json_object,
    validate_fields,
)

pytestmark = pytest.mark.unit


def _field(name: str, var_type: VarType = VarType.STRING, **extra: Any) -> FieldDecl:
    return FieldDecl.model_validate({"name": name, "type": var_type.value, **extra})


def _invalid(call: Any) -> str:
    with pytest.raises(NodeExecutionError) as caught:
        call()
    assert caught.value.code is RunErrorCode.OUTPUT_INVALID
    return caught.value.message


def test_schema_lists_every_field_as_required_and_optional_ones_as_nullable() -> None:
    schema = fields_schema(
        [
            _field("city", required=True, description="出发城市"),
            _field("days", VarType.NUMBER),
            _field("tags", VarType.ARRAY_STRING, label="标签"),
            _field("", VarType.BOOLEAN),
        ]
    )
    assert schema == {
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "出发城市"},
            "days": {"type": ["number", "null"]},
            "tags": {"type": ["array", "null"], "items": {"type": "string"}, "description": "标签"},
        },
        "required": ["city", "days", "tags"],
        "additionalProperties": False,
    }


def test_all_nullable_lets_required_fields_be_null() -> None:
    schema = fields_schema([_field("city", required=True)], all_nullable=True)
    assert schema["properties"]["city"]["type"] == ["string", "null"]
    assert schema["required"] == ["city"]


def test_options_become_an_enum_and_max_length_goes_into_the_description() -> None:
    schema = fields_schema(
        [
            _field("level", options=["高", "低"]),
            _field("summary", required=True, max_length=50, description="摘要"),
        ]
    )
    assert schema["properties"]["level"]["enum"] == ["高", "低", None]
    summary = schema["properties"]["summary"]
    assert summary["description"] == "摘要（不超过 50 个字符）"
    assert "maxLength" not in summary


def test_json_format_asks_for_a_named_json_schema() -> None:
    schema = fields_schema([_field("city")])
    response_format = json_format(schema, "llm_output")
    assert response_format.kind == "json_schema"
    assert response_format.schema_name == "llm_output"
    assert response_format.json_schema == schema


@pytest.mark.parametrize(
    "text",
    ['{"city": "上海"}', '```json\n{"city": "上海"}\n```', '  {"city": "上海"}\n'],
)
def test_parse_accepts_plain_and_fenced_json(text: str) -> None:
    assert parse_json_object(text) == {"city": "上海"}


@pytest.mark.parametrize("text", ["上海", "", '{"city": ', '{"n": NaN}'])
def test_parse_rejects_text_that_is_not_json(text: str) -> None:
    assert "不是合法的 JSON" in _invalid(lambda: parse_json_object(text))


@pytest.mark.parametrize("text", ['["上海"]', "42", '"上海"', "null"])
def test_parse_rejects_json_that_is_not_an_object(text: str) -> None:
    assert "不是 JSON 对象" in _invalid(lambda: parse_json_object(text))


def test_validate_returns_declared_fields_and_ignores_extra_keys() -> None:
    fields = [_field("city", required=True), _field("days", VarType.NUMBER)]
    values = validate_fields({"city": "上海", "extra": 1}, fields)
    assert values == {"city": "上海", "days": None}


def test_validate_rejects_a_missing_required_field() -> None:
    fields = [_field("city", required=True)]
    assert "缺少必填字段 city" in _invalid(lambda: validate_fields({"city": None}, fields))
    assert validate_fields({}, fields, all_nullable=True) == {"city": None}


@pytest.mark.parametrize(
    ("var_type", "value"),
    [
        (VarType.STRING, 1),
        (VarType.NUMBER, "3"),
        (VarType.NUMBER, True),
        (VarType.BOOLEAN, "true"),
        (VarType.OBJECT, ["a"]),
        (VarType.ARRAY_STRING, ["a", 1]),
        (VarType.ARRAY_NUMBER, [1, False]),
        (VarType.ARRAY_STRING, "a"),
    ],
)
def test_validate_rejects_values_of_the_wrong_type(var_type: VarType, value: Any) -> None:
    fields = [_field("value", var_type)]
    message = _invalid(lambda: validate_fields({"value": value}, fields))
    assert message == f"字段 value 应为 {var_type.value}"


@pytest.mark.parametrize(
    ("var_type", "value"),
    [
        (VarType.STRING, "上海"),
        (VarType.NUMBER, 3),
        (VarType.NUMBER, 2.5),
        (VarType.BOOLEAN, False),
        (VarType.OBJECT, {"a": 1}),
        (VarType.ARRAY_STRING, []),
        (VarType.ARRAY_NUMBER, [1, 2.5]),
    ],
)
def test_validate_accepts_values_of_the_declared_type(var_type: VarType, value: Any) -> None:
    fields = [_field("value", var_type)]
    assert validate_fields({"value": value}, fields) == {"value": value}


def test_validate_checks_options_and_length() -> None:
    fields = [_field("level", options=["高", "低"]), _field("name", max_length=2)]
    assert "不在可选值里" in _invalid(lambda: validate_fields({"level": "中"}, fields))
    assert "超过 2 个字符" in _invalid(lambda: validate_fields({"name": "张三丰"}, fields))
    valid = {"level": "高", "name": "张三"}
    assert validate_fields(valid, fields) == valid
