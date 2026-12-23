"""analyze（10.3）：按类型注解和 docstring 生成参数的 schema 草稿，不调用入口。"""

from __future__ import annotations

import types
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest

from runner import usercode
from runner.analyze import (
    DEFAULT_MAX_BYTES,
    ENUM_MAX_VALUES,
    TEXT_MAX_CHARS,
    analyze,
    schema_for,
    split_docstring,
    validate,
)
from runner.jsonsafe import ValueProblem
from runner.protocol import OUTPUT_INVALID, OUTPUT_TOO_LARGE

TOOL_SOURCE = '''\
from typing import Literal


def main(
    city: str,
    days: int = 3,
    unit: Literal["c", "f"] = "c",
    tags: list[str] | None = None,
    *,
    detailed: bool = False,
    ctx,
) -> dict:
    """查询城市的天气预报。

    返回逐日的最高、最低气温。

    Args:
        city: 城市名，比如
            上海、北京。
        days (int): 预报的天数，
            最多 7 天。
        unit: 温度单位。
        detailed: 是否返回逐小时的数据。
    """
    return {}
'''


def _load(tmp_path: Path, source: str) -> types.ModuleType:
    path = tmp_path / "main.py"
    path.write_text(source, encoding="utf-8", newline="\n")
    return usercode.load_module(str(path))


@pytest.mark.parametrize(
    ("annotation", "schema"),
    [
        (str, {"type": "string"}),
        (int, {"type": "integer"}),
        (float, {"type": "number"}),
        (bool, {"type": "boolean"}),
        (list, {"type": "array"}),
        (list[int], {"type": "array", "items": {"type": "integer"}}),
        (list[Any], {"type": "array"}),
        (dict, {"type": "object"}),
        (dict[str, int], {"type": "object"}),
        (Literal["a", "b"], {"type": "string", "enum": ["a", "b"]}),
        (Literal[1, 2], {"type": "integer", "enum": [1, 2]}),
        (int | None, {"type": "integer"}),
        (Annotated[float, "单位：米"], {"type": "number"}),
    ],
)
def test_schema_for_supported_annotations(annotation: object, schema: dict[str, Any]) -> None:
    assert schema_for(annotation) == schema


@pytest.mark.parametrize(
    "annotation",
    [Any, int | str, Literal[1, "a"], bytes, Callable[[int], str], "str", None, type(None)],
)
def test_schema_for_unsupported_annotations_is_none(annotation: object) -> None:
    assert schema_for(annotation) is None


def test_typing_optional_in_user_code(tmp_path: Path, user_module: None) -> None:
    source = "from typing import Optional\n\n\ndef main(name: Optional[str] = None):\n    pass\n"
    (item,) = analyze(_load(tmp_path, source).main)["parameters"]
    assert item["schema"] == {"type": "string"}
    assert item["default"] is None


def test_literal_with_too_many_values_is_dropped() -> None:
    values = tuple(range(ENUM_MAX_VALUES + 1))
    assert schema_for(Literal[values]) is None


def test_array_nesting_stops_at_three_levels() -> None:
    schema = schema_for(list[list[list[list[int]]]])
    assert schema == {"type": "array", "items": {"type": "array", "items": {"type": "array"}}}


def test_docstring_summary_and_google_style_args() -> None:
    doc = """Fetch the forecast
    for a city.

    Args:
        city (str): City name,
            for example Paris.
        *args: Ignored.
    Returns:
        A dict.
    """
    summary, descriptions = split_docstring(doc)
    assert summary == "Fetch the forecast for a city."
    assert descriptions == {"city": "City name, for example Paris.", "args": "Ignored."}


def test_docstring_with_chinese_section_header() -> None:
    summary, descriptions = split_docstring("求和。\n\n参数：\n    a：第一个数\n    b：第二个数\n")
    assert summary == "求和。"
    assert descriptions == {"a": "第一个数", "b": "第二个数"}


def test_docstring_missing() -> None:
    assert split_docstring(None) == ("", {})


def test_analyze_a_tool_entry(tmp_path: Path, user_module: None) -> None:
    info = analyze(_load(tmp_path, TOOL_SOURCE).main)
    assert info["found"]
    assert not info["is_async"]
    assert info["takes_ctx"]
    assert not info["has_var_args"]
    assert info["summary"] == "查询城市的天气预报。"
    by_name = {item["name"]: item for item in info["parameters"]}
    assert list(by_name) == ["city", "days", "unit", "tags", "detailed"]
    assert by_name["city"] == {
        "name": "city",
        "keyword_only": False,
        "has_default": False,
        "description": "城市名，比如上海、北京。",
        "schema": {"type": "string"},
    }
    assert by_name["days"]["default"] == 3
    assert by_name["days"]["description"] == "预报的天数，最多 7 天。"
    assert by_name["unit"]["schema"] == {"type": "string", "enum": ["c", "f"]}
    assert by_name["tags"]["schema"] == {"type": "array", "items": {"type": "string"}}
    assert by_name["tags"]["default"] is None
    assert by_name["detailed"]["keyword_only"]
    assert by_name["detailed"]["schema"] == {"type": "boolean"}


def test_analyze_flags_and_defaults(tmp_path: Path, user_module: None) -> None:
    source = (
        "async def main(a, /, b=object(), *rest, c: 'Missing' = 'x' * 5000, **extra):\n    pass\n"
    )
    info = analyze(_load(tmp_path, source).main)
    assert info["is_async"]
    assert info["has_var_args"]
    assert info["has_positional_only"]
    assert not info["takes_ctx"]
    by_name = {item["name"]: item for item in info["parameters"]}
    assert list(by_name) == ["a", "b", "c"]
    assert by_name["b"]["has_default"]
    assert "default" not in by_name["b"]  # 转不成 JSON
    assert "default" not in by_name["c"]  # 超过 DEFAULT_MAX_BYTES
    assert "schema" not in by_name["c"]  # 注解求值失败
    assert len("x" * 5000) > DEFAULT_MAX_BYTES


def test_positional_ctx_is_an_ordinary_parameter(tmp_path: Path, user_module: None) -> None:
    info = analyze(_load(tmp_path, "def main(ctx):\n    pass\n").main)
    assert not info["takes_ctx"]
    assert [item["name"] for item in info["parameters"]] == ["ctx"]


@pytest.mark.parametrize("entry", [None, 3, "main"])
def test_missing_or_non_callable_entry(entry: object) -> None:
    info = analyze(entry)
    assert not info["found"]
    assert info["parameters"] == []


def test_long_summary_is_clipped() -> None:
    def entry() -> None:
        pass

    entry.__doc__ = "很长" * TEXT_MAX_CHARS
    assert len(analyze(entry)["summary"]) == TEXT_MAX_CHARS


def test_validate_keeps_known_fields(tmp_path: Path, user_module: None) -> None:
    info = analyze(_load(tmp_path, TOOL_SOURCE).main)
    raw: dict[str, Any] = {**info, "unexpected": True}
    assert validate(raw, 1024 * 1024) == info


@pytest.mark.parametrize(
    "mutate",
    [
        lambda info: info.pop("found"),
        lambda info: info.update(found="yes"),
        lambda info: info.update(parameters={}),
        lambda info: info["parameters"].append("x"),
        lambda info: info["parameters"].append(
            {"name": "1bad", "keyword_only": False, "has_default": False, "description": ""}
        ),
        lambda info: info["parameters"][0].update(schema=[1]),
        lambda info: info["parameters"][0].update(default=float("nan")),
        lambda info: info.update(summary=None),
    ],
)
def test_validate_rejects_malformed_analysis(
    tmp_path: Path, user_module: None, mutate: Callable[[dict[str, Any]], object]
) -> None:
    raw: dict[str, Any] = dict(analyze(_load(tmp_path, TOOL_SOURCE).main))
    mutate(raw)
    with pytest.raises(ValueProblem) as caught:
        validate(raw, 1024 * 1024)
    assert caught.value.code == OUTPUT_INVALID


def test_validate_checks_the_size(tmp_path: Path, user_module: None) -> None:
    info = analyze(_load(tmp_path, TOOL_SOURCE).main)
    with pytest.raises(ValueProblem) as caught:
        validate(info, 100)
    assert caught.value.code == OUTPUT_TOO_LARGE
