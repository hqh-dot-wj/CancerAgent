"""第一道脱敏（第 7 节）：共用样例、先脱敏后截断、批量脱敏。"""

from __future__ import annotations

from typing import Any

import pytest

from runner.jsonsafe import ELLIPSIS
from runner.redact import MARKER, MIN_VARIANT_LENGTH, NO_REDACTION, Redactor, variants
from tests.redaction_support import (
    FRAGMENT_MAX_CHARS,
    LONG_SECRET,
    OTHER_SECRET,
    SECRET,
    load_fixtures,
    longest_fragment,
)

FIXTURES = load_fixtures()


def _named(cases: list[dict[str, Any]]) -> Any:
    return pytest.mark.parametrize("case", cases, ids=[case["name"] for case in cases])


def test_fixture_constants_match() -> None:
    assert FIXTURES["marker"] == MARKER
    assert FIXTURES["min_variant_length"] == MIN_VARIANT_LENGTH


@_named(FIXTURES["variant_cases"])
def test_variant_sets_match_fixtures(case: dict[str, Any]) -> None:
    assert set(variants(case["secret"])) == set(case["variants"])


@_named(FIXTURES["text_cases"])
def test_text_cases_match_fixtures(case: dict[str, Any]) -> None:
    assert Redactor(case["secrets"]).redact(case["input"]) == case["expected"]


@_named(FIXTURES["json_cases"])
def test_json_cases_match_fixtures(case: dict[str, Any]) -> None:
    assert Redactor(case["secrets"]).redact_json(case["input"]) == case["expected"]


def test_empty_list_changes_nothing() -> None:
    assert NO_REDACTION.active is False
    assert NO_REDACTION.max_bytes == 0
    assert NO_REDACTION.redact(SECRET) == SECRET
    assert NO_REDACTION.redact_prefix(SECRET, 4) == SECRET[:4]
    assert NO_REDACTION.clip("x" * 10, 5) == "xxxx" + ELLIPSIS
    assert NO_REDACTION.redact_json({SECRET: [SECRET]}) == {SECRET: [SECRET]}


def test_max_sizes_cover_the_longest_variant() -> None:
    redactor = Redactor([SECRET, "测试密钥值-test-01"])
    longest = max([*variants(SECRET), *variants("测试密钥值-test-01")], key=len)
    assert redactor.max_chars == len(longest)
    assert redactor.max_bytes >= len(longest.encode("utf-8"))


@pytest.mark.parametrize("before", [1, len(LONG_SECRET) // 2, len(LONG_SECRET) - 1])
def test_prefix_replaces_a_secret_cut_at_the_end(before: int) -> None:
    text = "x" * 100 + LONG_SECRET + "y" * 100
    end = 100 + before
    kept = Redactor([LONG_SECRET]).redact_prefix(text, end)
    assert kept == "x" * 100 + MARKER
    assert longest_fragment(kept, LONG_SECRET) <= FRAGMENT_MAX_CHARS


def test_prefix_keeps_text_before_the_end_untouched() -> None:
    redactor = Redactor([SECRET])
    text = f"a{SECRET}b{SECRET}"
    assert redactor.redact_prefix(text, 1) == "a"
    assert redactor.redact_prefix(text, len(SECRET) + 2) == f"a{MARKER}b"


@pytest.mark.parametrize("before", [1, len(LONG_SECRET) // 2, len(LONG_SECRET) - 1])
def test_clip_never_shows_the_head_of_a_secret_at_the_cut(before: int) -> None:
    limit = 50
    end = limit - len(ELLIPSIS)
    text = "x" * (end - before) + LONG_SECRET + "y" * 100
    clipped = Redactor([LONG_SECRET]).clip(text, limit)
    assert len(clipped) <= limit
    assert clipped.endswith(ELLIPSIS)
    assert longest_fragment(clipped, LONG_SECRET) <= FRAGMENT_MAX_CHARS


def test_clip_short_text_only_redacts() -> None:
    redactor = Redactor([SECRET])
    assert redactor.clip(f"[{SECRET}]", 100) == f"[{MARKER}]"


def test_redact_strings_matches_one_by_one() -> None:
    redactor = Redactor([SECRET, OTHER_SECRET])
    texts = [SECRET, f"a{OTHER_SECRET}b", "", "plain", f"{SECRET}{OTHER_SECRET}"]
    assert redactor.redact_strings(texts) == [redactor.redact(text) for text in texts]
    with_nul = ["a\x00" + SECRET, SECRET[:10] + "\x00" + SECRET[10:]]
    assert redactor.redact_strings(with_nul) == [redactor.redact(text) for text in with_nul]


def test_hits_never_join_across_strings() -> None:
    redactor = Redactor([SECRET])
    halves = [SECRET[:10], SECRET[10:]]
    assert redactor.redact_strings(halves) == halves


def test_json_redaction_leaves_non_strings_alone() -> None:
    redactor = Redactor([SECRET])
    value = {"a": [1, 2.5, True, None, {"b": SECRET}], SECRET: "x"}
    assert redactor.redact_json(value) == {"a": [1, 2.5, True, None, {"b": MARKER}], MARKER: "x"}
