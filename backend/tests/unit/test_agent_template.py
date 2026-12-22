"""模板切分（docs/design/agent-v1.md 第 2.6 节）。识别样例的对照表在 test_agent_dsl_fixtures.py。"""

from __future__ import annotations

import pytest

from app.agent.dsl.template import (
    PLACEHOLDER_RE,
    RefSegment,
    TextSegment,
    parse_template,
    template_refs,
)

pytestmark = pytest.mark.unit


def test_regex_is_the_documented_one() -> None:
    assert PLACEHOLDER_RE.pattern == r"\{\{#([a-z][a-z0-9_]{0,31})\.([a-z][a-z0-9_]{0,63})#\}\}"


def test_empty_template_has_no_segments() -> None:
    assert parse_template("") == ()
    assert template_refs("") == ()


def test_plain_text_is_one_segment() -> None:
    assert parse_template("你好 {name}") == (TextSegment("你好 {name}"),)
    assert template_refs("你好 {name}") == ()


def test_refs_split_the_text_and_keep_the_raw_placeholder() -> None:
    assert parse_template("问：{{#start.query#}}！") == (
        TextSegment("问："),
        RefSegment("start", "query", "{{#start.query#}}"),
        TextSegment("！"),
    )


def test_adjacent_refs_have_no_empty_text_between() -> None:
    assert parse_template("{{#a.b#}}{{#c.d#}}") == (
        RefSegment("a", "b", "{{#a.b#}}"),
        RefSegment("c", "d", "{{#c.d#}}"),
    )


def test_text_that_only_looks_like_a_placeholder_stays_one_segment() -> None:
    text = "{{#Start.query#}} 和 {{#start.query#} 和 {{ #a.b# }}"
    assert parse_template(text) == (TextSegment(text),)


def test_segments_join_back_to_the_original_text() -> None:
    text = "a{{#x.y#}}b{{{#z.w#}}}c\n{{#x.y#}}"
    segments = parse_template(text)
    joined = "".join(item.text if isinstance(item, TextSegment) else item.raw for item in segments)
    assert joined == text
    assert sum(isinstance(item, RefSegment) for item in segments) == len(
        PLACEHOLDER_RE.findall(text)
    )


def test_template_refs_dedupe_by_first_occurrence() -> None:
    assert template_refs("{{#b.x#}}{{#a.y#}}{{#b.x#}}{{#a.z#}}") == (
        ("b", "x"),
        ("a", "y"),
        ("a", "z"),
    )


def test_segments_compare_by_value() -> None:
    """不可变的值对象：能放进集合，同样的内容算同一个。"""
    first = RefSegment("start", "query", "{{#start.query#}}")
    second = RefSegment("start", "query", "{{#start.query#}}")
    assert {first, second, TextSegment("x"), TextSegment("x")} == {first, TextSegment("x")}
