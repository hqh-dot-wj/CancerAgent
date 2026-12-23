"""返回值的检查（5.4）：根是对象，数有限，整数不越界，没有 \\u0000，嵌套和大小不超限。"""

from __future__ import annotations

import json
import math
from typing import Any

import pytest

from runner.jsonsafe import (
    REPLACEMENT_CHAR,
    ValueProblem,
    clean_text,
    clip_chars,
    encode_output,
    loads_strict,
    utf8_size,
    within_depth,
)
from runner.protocol import MAX_SAFE_INTEGER, OUTPUT_INVALID, OUTPUT_MAX_DEPTH, OUTPUT_TOO_LARGE

LIMIT = 1024


def _nested(depth: int) -> dict[str, Any]:
    """根算第 1 层，共 depth 层对象。"""
    value: dict[str, Any] = {}
    for _ in range(depth - 1):
        value = {"a": value}
    return value


def _problem(value: object, limit: int = LIMIT) -> ValueProblem:
    with pytest.raises(ValueProblem) as caught:
        encode_output(value, limit)
    return caught.value


def test_encodes_compact_json_without_escaping_non_ascii() -> None:
    assert encode_output({"城市": "上海", "n": [1, 2.5, None, True]}, LIMIT) == (
        '{"城市":"上海","n":[1,2.5,null,true]}'
    )


@pytest.mark.parametrize("value", [[1, 2], "text", 3, None, (1,)])
def test_root_must_be_an_object(value: object) -> None:
    problem = _problem(value)
    assert problem.code == OUTPUT_INVALID
    assert "dict" in problem.message


@pytest.mark.parametrize("number", [math.nan, math.inf, -math.inf])
def test_rejects_non_finite_numbers(number: float) -> None:
    assert _problem({"x": [number]}).code == OUTPUT_INVALID


def test_integers_must_fit_in_53_bits() -> None:
    assert encode_output({"a": MAX_SAFE_INTEGER, "b": -MAX_SAFE_INTEGER}, LIMIT)
    problem = _problem({"a": {"b": [MAX_SAFE_INTEGER + 1]}})
    assert problem.code == OUTPUT_INVALID
    assert "$.a.b[0]" in problem.message


@pytest.mark.parametrize(
    "value", [{"s": "a\u0000b"}, {"a\u0000": 1}, {"s": "\ud800"}, {"k": {"\udfff": 1}}]
)
def test_rejects_nul_and_lone_surrogates_in_strings_and_keys(value: dict[str, Any]) -> None:
    assert _problem(value).code == OUTPUT_INVALID


def test_nesting_depth_counts_the_root_as_one() -> None:
    assert encode_output(_nested(OUTPUT_MAX_DEPTH), LIMIT)
    problem = _problem(_nested(OUTPUT_MAX_DEPTH + 1))
    assert problem.code == OUTPUT_INVALID
    assert "嵌套" in problem.message


def test_deeply_nested_values_do_not_crash() -> None:
    value: list[Any] = []
    for _ in range(100_000):
        value = [value]
    assert _problem({"a": value}).code == OUTPUT_INVALID


@pytest.mark.parametrize(
    "value",
    [{"x": object()}, {"x": {1, 2}}, {(1, 2): "tuple key"}, {"x": b"bytes"}],
)
def test_rejects_values_json_cannot_represent(value: dict[Any, Any]) -> None:
    assert _problem(value).code == OUTPUT_INVALID


def test_rejects_circular_references() -> None:
    value: dict[str, Any] = {}
    value["self"] = value
    assert _problem(value).code == OUTPUT_INVALID


def test_size_limit_is_measured_in_utf8_bytes_of_the_compact_text() -> None:
    value = {"s": "汉" * 10}
    size = utf8_size(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    assert encode_output(value, size)
    problem = _problem(value, size - 1)
    assert problem.code == OUTPUT_TOO_LARGE
    assert str(size) in problem.message


def test_loads_strict_rejects_nan_tokens() -> None:
    for text in ('{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}'):
        with pytest.raises(ValueError):
            loads_strict(text)


def test_clean_text_replaces_nul_and_lone_surrogates() -> None:
    assert clean_text("a\u0000b\ud800c") == f"a{REPLACEMENT_CHAR}b{REPLACEMENT_CHAR}c"


def test_clip_chars_marks_the_cut() -> None:
    assert clip_chars("abc", 3) == "abc"
    clipped = clip_chars("abcdef", 4)
    assert len(clipped) == 4
    assert clipped.endswith("…")


def test_within_depth_counts_objects_and_arrays_only() -> None:
    assert within_depth({"a": [1, {"b": "x"}]}, 3)
    assert not within_depth({"a": [1, {"b": "x"}]}, 2)
    assert within_depth("scalar", 1)
