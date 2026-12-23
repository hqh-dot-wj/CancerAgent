"""第二道脱敏（app/toolhub/executor/redact.py）按 executor-fixtures/redaction.json 逐条核对。

- variant_cases：一个密钥生成的变体集合和样例完全相同（样例按码点升序、去重）；
- text_cases：对一段文本脱敏的结果相同；
- json_cases：对 JSON 值脱敏的结果相同，按解析后的值比，不比键的顺序；
- 另测名单复用、短文本、空名单这几处实现上的取舍。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.toolhub.executor.redact import (
    MARKER,
    MIN_VARIANT_LENGTH,
    Redactor,
    redact_json,
    redact_text,
    secret_variants,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[4] / "docs" / "api" / "executor-fixtures"
DATA: dict[str, Any] = json.loads((FIXTURES / "redaction.json").read_text(encoding="utf-8"))
SECRET = "test-secret-value-01"


def _ids(cases: list[dict[str, Any]]) -> list[str]:
    return [case["name"] for case in cases]


def test_marker_and_min_length_match_the_fixtures() -> None:
    assert DATA["marker"] == MARKER
    assert DATA["min_variant_length"] == MIN_VARIANT_LENGTH


@pytest.mark.parametrize("case", DATA["variant_cases"], ids=_ids(DATA["variant_cases"]))
def test_variants(case: dict[str, Any]) -> None:
    variants = secret_variants(case["secret"])
    assert variants == set(case["variants"])
    assert sorted(variants) == case["variants"]


@pytest.mark.parametrize("case", DATA["text_cases"], ids=_ids(DATA["text_cases"]))
def test_text(case: dict[str, Any]) -> None:
    assert redact_text(case["input"], case["secrets"]) == case["expected"]


@pytest.mark.parametrize("case", DATA["json_cases"], ids=_ids(DATA["json_cases"]))
def test_json(case: dict[str, Any]) -> None:
    assert redact_json(case["input"], case["secrets"]) == case["expected"]


def test_one_redactor_serves_every_field() -> None:
    redactor = Redactor([SECRET, "Q1w2E3r4T5y6U7i8O9p0-_aSdFgHjKlZx"])
    assert redactor.text(f"a {SECRET} b") == f"a {MARKER} b"
    assert redactor.value({"k": [SECRET, (SECRET, 1)]}) == {"k": [MARKER, [MARKER, 1]]}
    assert redactor.text("Q1w2E3r4T5y6U7i8O9p0-_aSdFgHjKlZx") == MARKER


def test_short_texts_and_empty_lists_pass_through() -> None:
    assert Redactor([SECRET]).text("short") == "short"
    assert Redactor([]).empty
    value = {"k": SECRET}
    assert Redactor([]).value(value) is value
    assert redact_text(SECRET, ["", "abc"]) == SECRET


def test_secret_split_across_lines_is_caught_line_by_line() -> None:
    secret = "line-one-aaaa\nline-two-bbbb"
    text = "x line-two-bbbb y line-one-aaaa"
    assert redact_text(text, [secret]) == f"x {MARKER} y {MARKER}"


def test_nothing_of_the_original_length_leaks() -> None:
    long_secret = "s" * 64
    assert redact_text(f"[{long_secret}]", [long_secret]) == f"[{MARKER}]"
    assert redact_text(f"[{SECRET}]", [SECRET]) == f"[{MARKER}]"
