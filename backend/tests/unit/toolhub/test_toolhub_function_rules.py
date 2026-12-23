"""函数工具草稿和配置值的校验规则（docs/design/executor-v1.md 10.3、10.4，toolhub-v1.md 6.3）。

纯函数，不连库、不起应用：
- input_schema、output_schema 的可移植子集：根、类型、关键字、嵌套层数、属性数、required；
- config_schema：类型、密钥项、名字、和沙箱基础变量重名；
- allowed_domains：规范化以后按沙箱出口代理的规则判定（policy.pattern_allowed 的那几条）、重复；
  发布时库里的草稿原样判定；
- analyze 的结果转成 schema 草稿、发布时核对签名；
- 配置值：放错地方、类型不对、密钥太短；密钥的修改。
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from pydantic import SecretStr

from app.core.errors import AppError
from app.toolhub.admin.function_analysis import analysis_json, analyze_out, signature_issues
from app.toolhub.admin.function_domains import domain_problem, normalize_domain
from app.toolhub.admin.function_schema import (
    config_schema_issues,
    domain_issues,
    portable_schema_issues,
)
from app.toolhub.admin.function_values import (
    check_values,
    config_items,
    normalized_config,
    secret_changes,
    updated_secrets,
)
from tests.helpers.toolhub_function_support import (
    analyzed,
    parameter,
    secret_config_schema,
    text_schema,
)

pytestmark = pytest.mark.unit


def _paths(issues: list[Any]) -> list[str]:
    return [issue.path for issue in issues]


def _input(schema: dict[str, Any]) -> list[str]:
    return _paths(portable_schema_issues(schema, "/input_schema", closed=True))


def _object(**properties: Any) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "additionalProperties": False}


# ---------------------------------------------------------------- 可移植子集


def test_the_default_schema_is_portable() -> None:
    assert _input(text_schema()) == []


def test_root_must_be_a_closed_object() -> None:
    assert _input({"type": "array"}) == ["/input_schema/type"]
    assert _input({"type": "object", "properties": {}}) == ["/input_schema/additionalProperties"]
    # output_schema 的根可以不写 additionalProperties
    open_root = {"type": "object", "properties": {"x": {"type": "string"}}}
    assert portable_schema_issues(open_root, "/output_schema", closed=False) == []


def test_every_property_names_one_portable_type() -> None:
    schema = _object(
        a={"description": "没写类型"},
        b={"type": ["string", "null"]},
        c={"type": "null"},
        d={"type": "integer"},
    )
    assert _input(schema) == [
        "/input_schema/properties/a/type",
        "/input_schema/properties/b/type",
        "/input_schema/properties/c/type",
    ]


@pytest.mark.parametrize("keyword", ["$ref", "oneOf", "anyOf", "allOf", "not", "if"])
def test_composition_and_references_are_rejected(keyword: str) -> None:
    schema = _object(a={"type": "string", keyword: {}})
    (issue,) = portable_schema_issues(schema, "/input_schema", closed=True)
    assert issue.path == f"/input_schema/properties/a/{keyword.replace('/', '~1')}"
    assert issue.message == f"不能用 {keyword}"


def test_keywords_outside_the_subset_and_on_the_wrong_type() -> None:
    schema = _object(
        a={"type": "string", "format": "email"},
        b={"type": "string", "minimum": 1},
        c={"type": "object", "patternProperties": {}},
        d={"type": "object", "additionalProperties": True},
    )
    assert _input(schema) == [
        "/input_schema/properties/a/format",
        "/input_schema/properties/b/minimum",
        "/input_schema/properties/c/patternProperties",
        "/input_schema/properties/d/additionalProperties",
    ]


def test_values_must_match_the_type() -> None:
    schema = _object(
        a={"type": "integer", "enum": [1, "two"]},
        b={"type": "string", "default": 3},
        c={"type": "number", "minimum": 5, "maximum": 1},
        d={"type": "string", "maxLength": -1},
        e={"type": "array", "maxItems": 1.5},
        f={"type": "string", "enum": []},
    )
    assert _input(schema) == [
        "/input_schema/properties/a/enum/1",
        "/input_schema/properties/b/default",
        "/input_schema/properties/c/minimum",
        "/input_schema/properties/d/maxLength",
        "/input_schema/properties/e/maxItems",
        "/input_schema/properties/f/enum",
    ]


def test_nesting_stops_at_three_levels() -> None:
    three = {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}
    assert _input(_object(a=three)) == []
    four = {"type": "array", "items": {"type": "array", "items": three["items"]}}
    assert _input(_object(a=four)) == ["/input_schema/properties/a/items/items/items"]


def test_at_most_fifty_properties_in_all() -> None:
    inner = {f"p{index}": {"type": "string"} for index in range(30)}
    nested = {"type": "object", "properties": inner, "additionalProperties": False}
    outer = {f"q{index}": {"type": "string"} for index in range(20)}
    assert _input(_object(**outer, nested=nested)) == ["/input_schema"]


def test_required_names_known_unique_properties() -> None:
    schema = text_schema() | {"required": ["text", "text", "missing"]}
    assert _input(schema) == ["/input_schema/required", "/input_schema/required/2"]


# ---------------------------------------------------------------- config_schema


def test_the_secret_config_schema_is_valid() -> None:
    assert config_schema_issues(secret_config_schema()) == []


def test_config_items_are_scalars_and_secrets_are_plain_strings() -> None:
    schema = {
        "type": "object",
        "properties": {
            "tags": {"type": "array"},
            "token": {"type": "integer", "x-secret": True},
            "password": {"type": "string", "x-secret": True, "default": "test-secret-value-01"},
            "flag": {"type": "boolean", "default": "yes"},
            "mode": {"type": "string", "x-secret": "yes"},
            "note": {"type": "string", "pattern": ".*"},
        },
    }
    assert _paths(config_schema_issues(schema)) == [
        "/config_schema/properties/tags/type",
        "/config_schema/properties/token/type",
        "/config_schema/properties/password/default",
        "/config_schema/properties/flag/default",
        "/config_schema/properties/mode/x-secret",
        "/config_schema/properties/note/pattern",
    ]


@pytest.mark.parametrize("name", ["home", "path", "https_proxy", "python_path", "ld_preload"])
def test_names_must_not_clash_with_sandbox_variables(name: str) -> None:
    schema = {"type": "object", "properties": {name: {"type": "string"}}}
    (issue,) = config_schema_issues(schema)
    assert issue.path == f"/config_schema/properties/{name}"
    assert "基础变量" in issue.message


def test_config_names_root_and_required() -> None:
    schema = {
        "type": "object",
        "properties": {"Bad-Name": {"type": "string"}},
        "required": ["absent"],
        "additionalProperties": False,
    }
    assert _paths(config_schema_issues(schema)) == [
        "/config_schema/additionalProperties",
        "/config_schema/properties/Bad-Name",
        "/config_schema/required/0",
    ]
    too_many = {"type": "object", "properties": {f"k{i}": {"type": "string"} for i in range(21)}}
    assert _paths(config_schema_issues(too_many)) == ["/config_schema/properties"]


# ---------------------------------------------------------------- allowed_domains


def test_domains_are_normalized() -> None:
    assert normalize_domain(" API.Example.COM. ") == "api.example.com"
    assert normalize_domain("*.Example.com") == "*.example.com"
    assert normalize_domain("bücher.example") == "xn--bcher-kva.example"
    assert normalize_domain("*.Bücher.example") == "*.xn--bcher-kva.example"
    assert normalize_domain("a-1.b2.example") == "a-1.b2.example"


LONG_LABEL = "a" * 64
LONG_HOST = ".".join(["a" * 63] * 4)  # 255 个字符


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("localhost", "至少两级，如 example.com"),
        ("*.com", "*. 后面至少两级，如 *.example.com"),
        ("10.0.0.1", "不能是 IP，要写域名"),
        ("[::1]", "不能是 IP，要写域名"),
        ("2001:db8::1", "不能是 IP，要写域名"),
        ("example.com:443", "不能是 IP，要写域名"),
        ("[example.com]", "不能是 IP，要写域名"),
        ("example.123", "最后一级不能是纯数字或以 0x 开头，会被当成 IP"),
        ("api.example.0x1f", "最后一级不能是纯数字或以 0x 开头，会被当成 IP"),
        ("api.example.0xzz", "最后一级不能是纯数字或以 0x 开头，会被当成 IP"),
        ("a.*.example.com", "每一级 1–63 个小写字母、数字或连字符，不以连字符开头或结尾"),
        ("*.*.example.com", "每一级 1–63 个小写字母、数字或连字符，不以连字符开头或结尾"),
        ("-a.example.com", "每一级 1–63 个小写字母、数字或连字符，不以连字符开头或结尾"),
        ("a-.example.com", "每一级 1–63 个小写字母、数字或连字符，不以连字符开头或结尾"),
        ("a_b.example.com", "每一级 1–63 个小写字母、数字或连字符，不以连字符开头或结尾"),
        ("example..com", "每一级 1–63 个小写字母、数字或连字符，不以连字符开头或结尾"),
        ("example.com..", "每一级 1–63 个小写字母、数字或连字符，不以连字符开头或结尾"),
        (f"{LONG_LABEL}.example.com", "每一级 1–63 个小写字母、数字或连字符，不以连字符开头或结尾"),
        (LONG_HOST, "最长 253 个字符（不算 *.）"),
    ],
)
def test_domains_follow_the_egress_proxy_rules(raw: str, message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        normalize_domain(raw)


@pytest.mark.parametrize(
    "stored", ["API.example.com", "example.com.", " example.com", "bücher.example"]
)
def test_stored_domains_are_checked_as_they_are(stored: str) -> None:
    """发布时库里的草稿不再规范化：出口代理拿到的就是这一份。"""
    assert domain_problem(stored) is not None
    _, issues = domain_issues([stored], stored=True)
    assert [issue.path for issue in issues] == ["/allowed_domains/0"]
    assert domain_issues([stored])[1] == []


def test_domain_issues_point_at_the_item_and_catch_duplicates() -> None:
    domains, issues = domain_issues(["api.example.com", "localhost", "API.example.com"])
    assert domains == ["api.example.com"]
    assert [(issue.path, issue.message) for issue in issues] == [
        ("/allowed_domains/1", "至少两级，如 example.com"),
        ("/allowed_domains/2", "和第 1 项重复"),
    ]


# ---------------------------------------------------------------- analyze


def test_analysis_becomes_a_closed_schema_draft() -> None:
    result = analyzed(
        parameter("text", schema={"type": "string"}, description="要转换的文本"),
        parameter("times", schema={"type": "integer"}, has_default=True, default=2),
        parameter("hint", schema={"type": "string"}, has_default=True, default=None),
        parameter("blob", schema=None, has_default=True, default_known=False),
        has_positional_only=True,
        has_var_args=True,
    )
    assert result.analysis is not None
    out = analyze_out(result.analysis)
    assert out.description == "把文本转成大写。"
    assert out.input_schema == {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "要转换的文本"},
            "times": {"type": "integer", "default": 2},
            "hint": {"type": "string"},
            "blob": {},
        },
        "required": ["text"],
        "additionalProperties": False,
    }
    assert len(out.warnings) == 4
    assert any("blob" in warning and "类型注解" in warning for warning in out.warnings)
    stored = analysis_json(result.analysis)
    assert stored["parameters"][1]["default"] == 2
    assert stored["has_var_args"] is True


def test_signature_must_match_the_schema() -> None:
    result = analyzed(
        parameter("text", schema={"type": "string"}),
        parameter("extra", schema={"type": "string"}, has_default=True, default="x"),
        has_var_args=True,
    )
    assert result.analysis is not None
    schema = text_schema()
    schema["properties"]["gone"] = {"type": "string"}
    schema["required"] = ["text", "gone"]
    issues = signature_issues(result.analysis, schema)
    assert [(issue.path, issue.message) for issue in issues] == [
        ("/input_schema/properties", "main 有参数 extra，input_schema 里没有"),
        ("/input_schema/properties/gone", "main 没有参数 gone"),
        ("/source", "main 不能有 *args 或 **kwargs"),
    ]
    with_default = analyzed(parameter("text", has_default=True, default="a"))
    assert with_default.analysis is not None
    (issue,) = signature_issues(with_default.analysis, text_schema())
    assert issue.message == "参数 text 有默认值，不能写进 required"


# ---------------------------------------------------------------- 配置值


def _secret(value: str | None) -> SecretStr | None:
    return SecretStr(value) if value is not None else None


def test_values_go_where_the_schema_says() -> None:
    items = config_items(secret_config_schema())
    with pytest.raises(AppError) as caught:
        check_values(
            items,
            {"api_key": "x", "limit": "ten", "unknown": 1},
            {"region": _secret("test-secret-value-01"), "ghost": _secret("test-secret-value-01")},
        )
    assert caught.value.code == "FUNCTION_CONFIG_INVALID"
    paths = [item["path"] for item in caught.value.extensions["issues"]]
    assert paths == [
        "/config/api_key",
        "/config/limit",
        "/config/unknown",
        "/secrets/region",
        "/secrets/ghost",
    ]


def test_short_secrets_and_clearing_unknown_ones() -> None:
    items = config_items(secret_config_schema())
    with pytest.raises(AppError) as caught:
        check_values(items, {}, {"api_key": _secret("short")})
    assert caught.value.code == "SECRET_TOO_SHORT"
    assert "short" not in str(caught.value.detail)
    # null 是清掉：config_schema 里已经没有的旧密钥项也能清
    check_values(items, {"limit": 3.0}, {"old_token": None})
    assert normalized_config(items, {"limit": 3.0}) == {"limit": 3}


def test_secret_updates_set_clear_and_keep() -> None:
    current = {"api_key": "test-secret-value-01", "other": "test-secret-value-02"}
    changes = {"api_key": None, "new_key": _secret("test-secret-value-03")}
    assert updated_secrets(current, changes) == {
        "other": "test-secret-value-02",
        "new_key": "test-secret-value-03",
    }
    assert secret_changes(current, changes) == {"set": ["new_key"], "cleared": ["api_key"]}
    same = {"other": _secret("test-secret-value-02")}
    assert secret_changes(current, same) == {"set": [], "cleared": []}
