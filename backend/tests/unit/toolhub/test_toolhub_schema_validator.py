"""去掉 pattern 的 JSON Schema 校验器（docs/design/toolhub-v1.md 4.4）：execution/schemas.py。

关键字的语义（Draft 2020-12，兼容 draft-07 的写法）、只解析文档内的 $ref、忽略 pattern 和 format、
深度和步数上限、说明的格式（字段路径加原因，最多 5 条，不回显取值），以及 validate_arguments。
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from app.toolhub.execution.schema_run import DEPTH_MAX, STEPS_MAX, SchemaIssue
from app.toolhub.execution.schemas import (
    ARGUMENTS_INVALID_PREFIX,
    ISSUES_MAX,
    is_object_schema,
    schema_issues,
    validate_arguments,
)

pytestmark = pytest.mark.unit


def _paths(schema: Any, instance: Any) -> list[str]:
    return [issue.path for issue in schema_issues(schema, instance)]


def _ok(schema: Any, instance: Any) -> bool:
    return schema_issues(schema, instance) == []


# ---------------------------------------------------------------- 类型


@pytest.mark.parametrize(
    ("kind", "good", "bad"),
    [
        ("string", "a", 1),
        ("integer", 1, 1.5),
        ("integer", 2.0, True),
        ("number", 1.5, "1"),
        ("number", 3, False),
        ("boolean", True, 0),
        ("null", None, 0),
        ("array", [1], {"a": 1}),
        ("object", {"a": 1}, [1]),
    ],
)
def test_types(kind: str, good: Any, bad: Any) -> None:
    assert _ok({"type": kind}, good)
    assert not _ok({"type": kind}, bad)


def test_type_list_and_unknown_type() -> None:
    assert _ok({"type": ["string", "null"]}, None)
    assert not _ok({"type": ["string", "null"]}, 1)
    assert _ok({"type": "decimal"}, "anything")


def test_type_message_names_kinds_not_values() -> None:
    (issue,) = schema_issues({"type": "object", "properties": {"n": {"type": "string"}}}, {"n": 42})

    assert issue == SchemaIssue("/n", "类型应为 string（实际是 integer）")
    assert str(issue) == "/n：类型应为 string（实际是 integer）"


# ---------------------------------------------------------------- 对象


def test_required_properties_and_additional() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"type": "object", "properties": {"b": {"type": "integer"}}}},
        "required": ["a", "z"],
        "additionalProperties": False,
    }

    issues = schema_issues(schema, {"a": {"b": "x"}, "extra": 1})

    assert {str(issue) for issue in issues} == {
        "/：缺少必填字段 z",
        "/：不允许的字段 extra",
        "/a/b：类型应为 integer（实际是 string）",
    }


def test_additional_properties_schema_and_pattern_properties() -> None:
    schema = {"properties": {"a": {}}, "additionalProperties": {"type": "integer"}}
    assert _paths(schema, {"a": "x", "b": "y"}) == ["/b"]
    with_patterns = {
        "properties": {"a": {}},
        "patternProperties": {"^x": {"type": "integer"}},
        "additionalProperties": False,
    }
    assert _ok(with_patterns, {"a": 1, "xyz": "not checked", "other": 1})


def test_property_names_and_counts() -> None:
    schema = {"propertyNames": {"maxLength": 3}, "minProperties": 1, "maxProperties": 2}

    assert _ok(schema, {"abc": 1})
    assert not _ok(schema, {"abcd": 1})
    assert not _ok(schema, {})
    assert not _ok(schema, {"a": 1, "b": 2, "c": 3})


def test_dependent_required_and_dependencies() -> None:
    assert not _ok({"dependentRequired": {"card": ["cvv"]}}, {"card": "x"})
    assert _ok({"dependentRequired": {"card": ["cvv"]}}, {"other": 1})
    assert not _ok({"dependencies": {"card": ["cvv"]}}, {"card": "x"})
    schema = {"dependentSchemas": {"card": {"required": ["cvv"]}}}
    assert not _ok(schema, {"card": "x"})


def test_path_tokens_are_escaped() -> None:
    schema = {"properties": {"a/b": {"properties": {"c~d": {"type": "string"}}}}}

    assert _paths(schema, {"a/b": {"c~d": 1}}) == ["/a~1b/c~0d"]


# ---------------------------------------------------------------- 数组


def test_items_and_prefix_items() -> None:
    assert _paths({"items": {"type": "integer"}}, [1, "x", 3]) == ["/1"]
    schema = {"prefixItems": [{"type": "string"}], "items": {"type": "integer"}}
    assert _paths(schema, ["a", 1, "b"]) == ["/2"]
    assert _paths({"prefixItems": [{}], "items": False}, ["a", "b"]) == ["/1"]


def test_draft07_items_array_and_additional_items() -> None:
    schema = {"items": [{"type": "string"}], "additionalItems": False}

    assert _paths(schema, ["a", 1]) == ["/1"]
    assert _ok(schema, ["a"])


def test_contains_unique_and_sizes() -> None:
    assert not _ok({"contains": {"type": "string"}}, [1, 2])
    assert _ok({"contains": {"type": "string"}, "minContains": 2}, ["a", 1, "b"])
    assert not _ok({"contains": {"type": "string"}, "maxContains": 1}, ["a", "b"])
    assert not _ok({"uniqueItems": True}, [1, 1.0])
    assert not _ok({"uniqueItems": True}, [{"a": 1, "b": 2}, {"b": 2, "a": 1}])
    assert _ok({"uniqueItems": True}, [1, True, "1"])
    assert not _ok({"minItems": 2}, [1])
    assert not _ok({"maxItems": 1}, [1, 2])


# ---------------------------------------------------------------- 字符串、数字


def test_string_length_counts_code_points() -> None:
    assert _ok({"maxLength": 2}, "中文")
    assert _ok({"maxLength": 1}, "😀")
    assert not _ok({"minLength": 3}, "ab")


def test_pattern_and_format_are_ignored() -> None:
    evil = {"type": "string", "pattern": "^(a+)+$", "format": "email"}
    started = time.monotonic()

    assert _ok(evil, "a" * 5000 + "!")
    assert time.monotonic() - started < 1


def test_number_bounds_and_multiple_of() -> None:
    assert not _ok({"minimum": 1}, 0)
    assert not _ok({"maximum": 1}, 2)
    assert not _ok({"exclusiveMinimum": 1}, 1)
    assert not _ok({"exclusiveMaximum": 1}, 1)
    assert _ok({"exclusiveMinimum": True}, 0)
    assert _ok({"multipleOf": 0.1}, 0.3)
    assert not _ok({"multipleOf": 0.1}, 0.35)
    assert not _ok({"multipleOf": 2}, 3)
    assert _ok({"multipleOf": 0}, 3)


# ---------------------------------------------------------------- 组合、条件、枚举


def test_enum_and_const() -> None:
    assert _ok({"enum": [1, "a"]}, 1.0)
    assert not _ok({"enum": [True]}, 1)
    (issue,) = schema_issues({"enum": ["红", "绿"]}, "密码 hunter2")
    assert issue.message == '取值应为 "红"、"绿" 之一'
    assert _ok({"const": {"a": [1]}}, {"a": [1.0]})
    assert not _ok({"const": "x"}, "y")


def test_any_one_all_not() -> None:
    any_of = {"anyOf": [{"type": "string"}, {"type": "integer"}]}
    assert _ok(any_of, 1) and not _ok(any_of, [])
    one_of = {"oneOf": [{"type": "integer"}, {"minimum": 0}]}
    assert _ok(one_of, -1)
    assert not _ok(one_of, 1)
    assert not _ok({"allOf": [{"type": "integer"}, {"minimum": 5}]}, 3)
    assert not _ok({"not": {"type": "string"}}, "x")


def test_if_then_else() -> None:
    schema = {
        "if": {"properties": {"kind": {"const": "a"}}},
        "then": {"required": ["a"]},
        "else": {"required": ["b"]},
    }

    assert _ok(schema, {"kind": "a", "a": 1})
    assert not _ok(schema, {"kind": "a"})
    assert not _ok(schema, {"kind": "x"})


def test_boolean_schemas() -> None:
    assert _ok(True, {"anything": 1})
    assert [issue.message for issue in schema_issues(False, 1)] == ["不允许这个值"]
    assert _ok({"properties": {"a": True}}, {"a": 1})


# ---------------------------------------------------------------- $ref 与上限


def test_local_refs() -> None:
    schema = {
        "$defs": {"id": {"type": "string"}},
        "definitions": {"n": {"type": "integer"}},
        "properties": {"id": {"$ref": "#/$defs/id"}, "n": {"$ref": "#/definitions/n"}},
    }

    assert _paths(schema, {"id": 1, "n": "x"}) == ["/id", "/n"]


def test_remote_and_broken_refs_do_not_constrain() -> None:
    schema = {
        "properties": {
            "a": {"$ref": "https://example.com/schema.json"},
            "b": {"$ref": "#/$defs/missing"},
            "c": {"$ref": "other.json#/x"},
        }
    }

    assert _ok(schema, {"a": 1, "b": 2, "c": 3})


def test_recursive_ref_stops_at_depth_limit() -> None:
    schema = {"type": "object", "properties": {"child": {"$ref": "#"}}}
    instance: dict[str, Any] = {}
    node = instance
    for _ in range(DEPTH_MAX * 3):
        node["child"] = {}
        node = node["child"]
    node["child"] = "not an object"

    assert schema_issues(schema, instance) == []


def test_self_ref_loop_terminates() -> None:
    assert schema_issues({"$ref": "#"}, {"a": 1}) == []
    assert schema_issues({"allOf": [{"$ref": "#"}]}, 1) == []


def test_step_budget_bounds_work() -> None:
    schema = {"items": {"anyOf": [{"type": "string"}, {"type": "null"}]}}
    started = time.monotonic()

    # 步数用完以后的部分按通过处理：末尾那个不合规的整数不再报
    issues = schema_issues(schema, [None] * (STEPS_MAX * 2) + [1])

    assert time.monotonic() - started < 10
    assert issues == []
    assert _paths(schema, [None, 1]) == ["/1"]


def test_at_most_five_issues() -> None:
    schema = {"items": {"type": "string"}}

    issues = schema_issues(schema, list(range(20)))

    assert [issue.path for issue in issues] == [f"/{i}" for i in range(ISSUES_MAX)]


def test_non_schema_is_no_constraint() -> None:
    assert schema_issues("not a schema", 1) == []
    assert schema_issues(None, 1) == []


def test_long_paths_are_shortened() -> None:
    issue = SchemaIssue("/" + "k" * 500, "类型不对")

    assert len(str(issue).split("：")[0]) <= 160


# ---------------------------------------------------------------- validate_arguments


def test_validate_arguments_ok_and_message() -> None:
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "age": {"type": "integer", "minimum": 0}},
        "required": ["name"],
    }

    assert validate_arguments(schema, {"name": "a", "age": 3}) is None
    message = validate_arguments(schema, {"age": -1, "secret": "sk-live-abcdef"})

    assert message == f"{ARGUMENTS_INVALID_PREFIX}：/：缺少必填字段 name；/age：不能小于 0"
    assert "sk-live" not in message


def test_validate_arguments_does_not_echo_values() -> None:
    schema = {
        "properties": {
            "a": {"type": "integer"},
            "b": {"enum": ["x"]},
            "c": {"maxLength": 1},
            "d": {"const": 1},
        }
    }
    secret = "hunter2-secret"

    message = validate_arguments(schema, {"a": secret, "b": secret, "c": secret, "d": secret})

    assert message is not None
    assert secret not in message
    assert message.count("；") == 3


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({"type": "object"}, True),
        ({"type": ["object", "null"]}, True),
        ({"properties": {"a": {}}}, True),
        ({"type": "string"}, False),
        ({"type": ["object", "array"]}, False),
        ({}, False),
        ("object", False),
    ],
)
def test_is_object_schema(schema: Any, expected: bool) -> None:
    assert is_object_schema(schema) is expected
