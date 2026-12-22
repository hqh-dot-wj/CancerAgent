"""模板渲染与条件判断（docs/design/agent-v1.md 第 2.6、2.7 节）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from app.agent.dsl import CompareOp, Condition, ConditionItem, ConstValue, Ref, ValueOrRef
from app.runtime.engine.render import (
    RENDER_MAX_CHARS,
    evaluate_condition,
    evaluate_item,
    render_template,
    render_value,
    segments_text,
    template_segments,
)

pytestmark = pytest.mark.unit

VALUES: dict[tuple[str, str], Any] = {
    ("sys", "user_name"): "张三",
    ("start", "query"): "报销流程",
    ("llm", "text"): "答复",
    ("start", "count"): 3,
}


def _lookup(values: dict[tuple[str, str], Any]) -> Callable[[str, str], Any]:
    return lambda namespace, name: values.get((namespace, name))


def _resolve(left: Any) -> Callable[[ValueOrRef], Any]:
    """条件的左边固定是 start.left；右边是常量。"""

    def resolve(value: ValueOrRef) -> Any:
        if isinstance(value, ConstValue):
            return value.value
        return left if value.ref == ("start", "left") else None

    return resolve


def _item(op: CompareOp, right: Any = None) -> ConditionItem:
    right_value = None if right is None else ConstValue(value=right)
    return ConditionItem(left=Ref(ref=("start", "left")), op=op, right=right_value)


def _check(left: Any, op: CompareOp, right: Any = None) -> bool:
    return evaluate_item(_item(op, right), _resolve(left))


# ---------------------------------------------------------------- 替换规则


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("文本", "文本"),
        ("", ""),
        (None, ""),
        (3, "3"),
        (2.5, "2.5"),
        (True, "true"),
        (False, "false"),
        ([1, "二", None], '[1,"二",null]'),
        ({"名": "值", "n": [True]}, '{"名":"值","n":[true]}'),
        ({}, "{}"),
        ([], "[]"),
    ],
)
def test_replacement_rules(value: Any, expected: str) -> None:
    assert render_value(value) == expected


def test_placeholders_are_replaced_where_they_stand() -> None:
    text = "你好{{#sys.user_name#}}，问题：{{#start.query#}}；再说一遍：{{#start.query#}}"
    rendered = render_template(text, _lookup(VALUES))
    assert rendered.text == "你好张三，问题：报销流程；再说一遍：报销流程"
    assert not rendered.truncated


def test_numbers_render_as_json() -> None:
    assert render_template("共 {{#start.count#}} 条", _lookup(VALUES)).text == "共 3 条"


def test_missing_or_skipped_values_render_empty() -> None:
    assert render_template("[{{#other.text#}}]", _lookup(VALUES)).text == "[]"


@pytest.mark.parametrize(
    "text",
    [
        "{{#Start.query#}}",
        "{{ #start.query# }}",
        "{{#start.query}}",
        "{start.query}",
        "{{#start.query.x#}}",
        "{{#1abc.x#}}",
        "{{#start.#}}",
        "{{start.query}}",
    ],
)
def test_text_that_is_not_a_placeholder_is_kept(text: str) -> None:
    assert render_template(text, _lookup(VALUES)).text == text


def test_extra_braces_around_a_placeholder_are_kept() -> None:
    assert render_template("{{{#start.query#}}}", _lookup(VALUES)).text == "{报销流程}"


def test_empty_template_renders_empty() -> None:
    assert render_template("", _lookup(VALUES)).text == ""


def test_long_result_is_truncated() -> None:
    values = {("llm", "text"): "x" * (RENDER_MAX_CHARS + 10)}
    rendered = render_template("前{{#llm.text#}}后", _lookup(values))
    assert rendered.truncated
    assert len(rendered.text) == RENDER_MAX_CHARS
    assert rendered.text.startswith("前x")


def test_result_at_the_limit_is_not_truncated() -> None:
    values = {("llm", "text"): "x" * (RENDER_MAX_CHARS - 1)}
    rendered = render_template("前{{#llm.text#}}", _lookup(values))
    assert not rendered.truncated
    assert len(rendered.text) == RENDER_MAX_CHARS


def test_segments_join_back_to_the_template() -> None:
    text = "a{{#start.query#}}{{#llm.text#}} {b}"
    assert segments_text(template_segments(text)) == text


# ---------------------------------------------------------------- 条件：字符串


@pytest.mark.parametrize(
    ("left", "op", "right", "expected"),
    [
        ("报销", CompareOp.EQ, "报销", True),
        ("报销", CompareOp.EQ, "请假", False),
        ("报销", CompareOp.NE, "请假", True),
        ("报销", CompareOp.NE, "报销", False),
        ("报销流程", CompareOp.CONTAINS, "流程", True),
        ("报销流程", CompareOp.CONTAINS, "请假", False),
        ("报销流程", CompareOp.NOT_CONTAINS, "请假", True),
        ("报销流程", CompareOp.NOT_CONTAINS, "流程", False),
        ("报销流程", CompareOp.STARTS_WITH, "报销", True),
        ("报销流程", CompareOp.STARTS_WITH, "流程", False),
        ("报销流程", CompareOp.ENDS_WITH, "流程", True),
        ("报销流程", CompareOp.ENDS_WITH, "报销", False),
        ("报销", CompareOp.IN, ["请假", "报销"], True),
        ("报销", CompareOp.IN, ["请假"], False),
        ("报销", CompareOp.NOT_IN, ["请假"], True),
        ("报销", CompareOp.NOT_IN, ["报销"], False),
        ("", CompareOp.EMPTY, None, True),
        ("报销", CompareOp.EMPTY, None, False),
        ("报销", CompareOp.NOT_EMPTY, None, True),
        ("", CompareOp.NOT_EMPTY, None, False),
    ],
)
def test_string_operators(left: Any, op: CompareOp, right: Any, expected: bool) -> None:
    assert _check(left, op, right) is expected


def test_string_comparison_normalizes_to_nfc() -> None:
    composed, decomposed = "é", "e\u0301"
    assert _check(composed, CompareOp.EQ, decomposed)
    assert _check(f"café{decomposed}", CompareOp.CONTAINS, composed)
    assert _check(decomposed, CompareOp.IN, [composed])


# ---------------------------------------------------------------- 条件：数字、布尔


@pytest.mark.parametrize(
    ("left", "op", "right", "expected"),
    [
        (3, CompareOp.EQ, 3, True),
        (3, CompareOp.EQ, 3.0, True),
        (3, CompareOp.EQ, 4, False),
        (3, CompareOp.NE, 4, True),
        (3, CompareOp.NE, 3, False),
        (3, CompareOp.GT, 2, True),
        (3, CompareOp.GT, 3, False),
        (3, CompareOp.GE, 3, True),
        (3, CompareOp.GE, 4, False),
        (2, CompareOp.LT, 3, True),
        (3, CompareOp.LT, 3, False),
        (3, CompareOp.LE, 3, True),
        (4, CompareOp.LE, 3, False),
        (0.5, CompareOp.LT, 1, True),
        (0, CompareOp.EMPTY, None, False),
        (0, CompareOp.NOT_EMPTY, None, True),
    ],
)
def test_number_operators(left: Any, op: CompareOp, right: Any, expected: bool) -> None:
    assert _check(left, op, right) is expected


def test_booleans_are_not_numbers() -> None:
    assert not _check(True, CompareOp.EQ, 1)
    assert _check(True, CompareOp.NE, 1)
    assert not _check(True, CompareOp.GT, 0)
    assert not _check(1, CompareOp.GE, False)


@pytest.mark.parametrize(
    ("left", "op", "expected"),
    [
        (True, CompareOp.IS_TRUE, True),
        (False, CompareOp.IS_TRUE, False),
        (False, CompareOp.IS_FALSE, True),
        (True, CompareOp.IS_FALSE, False),
        (None, CompareOp.IS_TRUE, False),
        (None, CompareOp.IS_FALSE, False),
        (1, CompareOp.IS_TRUE, False),
        (0, CompareOp.IS_FALSE, False),
        (False, CompareOp.EMPTY, False),
        (False, CompareOp.NOT_EMPTY, True),
    ],
)
def test_boolean_operators(left: Any, op: CompareOp, expected: bool) -> None:
    assert _check(left, op) is expected


# ---------------------------------------------------------------- 条件：数组、对象、文件


@pytest.mark.parametrize(
    ("left", "op", "right", "expected"),
    [
        (["a", "b"], CompareOp.CONTAINS, "b", True),
        (["a", "b"], CompareOp.CONTAINS, "c", False),
        (["a", "b"], CompareOp.NOT_CONTAINS, "c", True),
        (["a", "b"], CompareOp.NOT_CONTAINS, "a", False),
        ([1, 2], CompareOp.CONTAINS, 2.0, True),
        ([True], CompareOp.CONTAINS, 1, False),
        ([False, True], CompareOp.CONTAINS, True, True),
        ([], CompareOp.EMPTY, None, True),
        (["a"], CompareOp.EMPTY, None, False),
        (["a"], CompareOp.NOT_EMPTY, None, True),
        ([], CompareOp.NOT_EMPTY, None, False),
        ({}, CompareOp.EMPTY, None, True),
        ({"k": 1}, CompareOp.EMPTY, None, False),
        ({"k": 1}, CompareOp.NOT_EMPTY, None, True),
        (
            {"id": "f1", "name": "a.pdf", "mime_type": "application/pdf", "size": 1},
            CompareOp.NOT_EMPTY,
            None,
            True,
        ),
        ([{"id": "f1"}], CompareOp.NOT_EMPTY, None, True),
    ],
)
def test_array_object_and_file_operators(
    left: Any, op: CompareOp, right: Any, expected: bool
) -> None:
    assert _check(left, op, right) is expected


# ---------------------------------------------------------------- 条件：null 与类型不符


@pytest.mark.parametrize(
    ("op", "right", "expected"),
    [
        (CompareOp.EQ, "x", False),
        (CompareOp.NE, "x", True),
        (CompareOp.CONTAINS, "x", False),
        (CompareOp.NOT_CONTAINS, "x", True),
        (CompareOp.STARTS_WITH, "x", False),
        (CompareOp.ENDS_WITH, "x", False),
        (CompareOp.IN, ["x"], False),
        (CompareOp.NOT_IN, ["x"], True),
        (CompareOp.GT, 1, False),
        (CompareOp.LE, 1, False),
        (CompareOp.EMPTY, None, True),
        (CompareOp.NOT_EMPTY, None, False),
    ],
)
def test_null_left_counts_as_empty(op: CompareOp, right: Any, expected: bool) -> None:
    assert _check(None, op, right) is expected


def test_mismatched_types_make_positive_operators_false() -> None:
    assert not _check("3", CompareOp.GT, 2)
    assert not _check(3, CompareOp.CONTAINS, "3")
    assert not _check("abc", CompareOp.CONTAINS, 1)
    assert not _check(3, CompareOp.STARTS_WITH, "3")
    assert not _check("a", CompareOp.IN, "abc")
    assert _check("a", CompareOp.NOT_IN, "abc")


def test_right_side_can_be_a_reference() -> None:
    item = ConditionItem(
        left=Ref(ref=("start", "left")), op=CompareOp.EQ, right=Ref(ref=("start", "other"))
    )

    def resolve(value: ValueOrRef) -> Any:
        assert isinstance(value, Ref)
        return {"left": "同一个", "other": "同一个"}[value.name]

    assert evaluate_item(item, resolve)


# ---------------------------------------------------------------- 条件：and、or


def _condition(logic: str, *items: ConditionItem) -> Condition:
    return Condition.model_validate({"logic": logic, "items": [i.model_dump() for i in items]})


def test_and_needs_every_item() -> None:
    yes, no = _item(CompareOp.CONTAINS, "报"), _item(CompareOp.CONTAINS, "假")
    assert evaluate_condition(_condition("and", yes, yes), _resolve("报销"))
    assert not evaluate_condition(_condition("and", yes, no), _resolve("报销"))


def test_or_needs_one_item() -> None:
    yes, no = _item(CompareOp.CONTAINS, "报"), _item(CompareOp.CONTAINS, "假")
    assert evaluate_condition(_condition("or", no, yes), _resolve("报销"))
    assert not evaluate_condition(_condition("or", no, no), _resolve("报销"))


def test_condition_without_items_is_false() -> None:
    assert not evaluate_condition(_condition("and"), _resolve("报销"))
    assert not evaluate_condition(_condition("or"), _resolve("报销"))


def test_incomplete_item_is_false() -> None:
    assert not evaluate_item(ConditionItem(left=None, op=CompareOp.EMPTY), _resolve(None))
    assert not evaluate_item(ConditionItem(left=Ref(ref=("start", "left"))), _resolve(None))
