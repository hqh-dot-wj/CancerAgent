"""存不进库的字符、套得太深的结构（app/runtime/json_values.py）：模型给的参数（harness/arguments.py），
和引擎收下的节点结果（engine/step_runner.py）。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.agent.enums import AgentKind
from app.model_hub.domain import CanonicalMessage, TextPart, ThinkingPart, ToolCallPart
from app.runtime.engine.context import (
    NodeContext,
    NodeError,
    NodeExecutionError,
    NodeOutcome,
    PlannedNode,
    failed,
)
from app.runtime.enums import RunErrorCode, RunStatus
from app.runtime.harness.arguments import history_message, parse_arguments
from app.runtime.json_values import (
    MAX_DEPTH,
    arguments_problem,
    storable,
    storable_json,
    too_deep,
)
from tests.helpers.runtime_fakes import EngineHarness, Script, engine_harness, graph_of

pytestmark = pytest.mark.unit

NUL, LONE, SHOWN = "\x00", "\ud83d", "\ufffd"


def _nested(levels: int, *, inside: Any = 1) -> dict[str, Any]:
    """对象套对象，一共 levels 层。"""
    value = inside
    for _ in range(levels):
        value = {"a": value}
    return value


def _too_deep_text(levels: int) -> str:
    return '{"a": ' * levels + "1" + "}" * levels


# ---------------------------------------------------------------- 换掉


def test_only_the_two_kinds_of_characters_are_replaced() -> None:
    assert storable(f"a{NUL}b{LONE}c") == f"a{SHOWN}b{SHOWN}c"
    kept = "换行\n制表\t删除\x7f零宽\u200b表情😀"
    assert storable(kept) == kept


def test_keys_and_values_are_replaced_at_every_level() -> None:
    given = {f"k{NUL}": [{"a": LONE}, ("x", NUL)], "n": 1, "ok": None}

    assert storable_json(given) == {f"k{SHOWN}": [{"a": SHOWN}, ["x", SHOWN]], "n": 1, "ok": None}
    assert given == {f"k{NUL}": [{"a": LONE}, ("x", NUL)], "n": 1, "ok": None}


def test_clean_values_are_given_back_as_they_are() -> None:
    given = {"a": [1, {"b": "字"}]}

    assert storable_json(given) is given
    assert storable_json(None) is None


def test_replacing_does_not_run_out_of_stack() -> None:
    value = storable_json(_nested(5000, inside=NUL))

    for _ in range(5000):
        value = value["a"]
    assert value == SHOWN


# ---------------------------------------------------------------- 能不能拿去调用


def test_depth_counts_objects_and_arrays() -> None:
    assert not too_deep("文本")
    assert not too_deep(_nested(MAX_DEPTH))
    assert too_deep(_nested(MAX_DEPTH + 1))
    assert too_deep(_nested(MAX_DEPTH, inside=[]))


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        ({"q": "正常"}, None),
        ({"ok": 1, "q": f"a{NUL}"}, r"参数 q 里有 NUL 字符（\u0000），不能调用"),
        ({"q": {"list": [{f"k{LONE}": 1}]}}, r"参数 q 里有孤立的代理字符（\ud83d），不能调用"),
        ({f"{NUL}q": 1}, rf"参数 {SHOWN}q 里有 NUL 字符（\u0000），不能调用"),
        (_nested(MAX_DEPTH + 1), "参数嵌套超过 64 层，不能调用"),
    ],
)
def test_the_first_problem_is_named(arguments: dict[str, Any], problem: str | None) -> None:
    assert arguments_problem(arguments) == problem


# ---------------------------------------------------------------- 模型给的参数


@pytest.mark.parametrize("raw", ["", "  \n", "{}"])
def test_no_text_means_no_arguments(raw: str) -> None:
    given = parse_arguments(raw)

    assert (given.values, given.problem, given.shown) == ({}, None, {})


def test_a_pair_of_escapes_is_one_character() -> None:
    given = parse_arguments(r'{"q": "\ud83d\ude00"}')

    assert (given.values, given.problem) == ({"q": "😀"}, None)


@pytest.mark.parametrize("raw", ["{oops", "[1, 2]", '"text"', "null", "[" * 100_000])
def test_arguments_must_be_an_object(raw: str) -> None:
    given = parse_arguments(raw)

    assert (given.values, given.problem) == ({}, "参数不是 JSON 对象")
    assert given.shown == raw


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        (r'{"q": "a\u0000"}', "NUL 字符"),
        (r'{"q": "\ud83d"}', "孤立的代理字符"),
        (f'{{"q": "{LONE}"}}', "孤立的代理字符"),
        (_too_deep_text(MAX_DEPTH + 1), "嵌套超过 64 层"),
    ],
)
def test_arguments_that_cannot_be_stored_are_shown_as_given(raw: str, problem: str) -> None:
    given = parse_arguments(raw)

    assert given.problem is not None
    assert problem in given.problem
    assert given.shown == raw


# ---------------------------------------------------------------- 对话历史里的那一份


def _history(arguments: str) -> CanonicalMessage:
    parts = (
        ThinkingPart("想一想", signature="sig", provider_protocol="anthropic"),
        TextPart("我查一下"),
        ToolCallPart("c1", "search", arguments, thought_signature="ts"),
    )
    return CanonicalMessage(role="assistant", parts=parts)


@pytest.mark.parametrize("raw", ['{"q":  "带空格"}', "{oops", "", r'{"q": "\ud83d\ude00"}'])
def test_the_reply_is_kept_word_for_word(raw: str) -> None:
    assert history_message(_history(raw)) == _history(raw)


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        (r'{"q": "a\u0000"}', f'{{"q": "a{SHOWN}"}}'),
        (f'{{"q": "{LONE}"}}', f'{{"q": "{SHOWN}"}}'),
        (f"{{oops{NUL}{LONE}", f"{{oops{SHOWN}{SHOWN}"),
    ],
)
def test_only_the_arguments_of_the_reply_are_replaced(raw: str, kept: str) -> None:
    assert history_message(_history(raw)) == _history(kept)


def test_arguments_too_deep_to_read_are_still_sendable() -> None:
    raw = f"{'[' * 100_000}{LONE}"

    (_thinking, _text, call) = history_message(_history(raw)).parts
    assert isinstance(call, ToolCallPart)
    assert json.dumps(call.arguments_json, ensure_ascii=False).encode("utf-8")


# ---------------------------------------------------------------- 节点的结果


def _chat(script: Script) -> EngineHarness:
    """开始 → 大模型 → 回复，回复转发大模型的文本。"""
    graph = graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start"},
            {"id": "llm", "type": "llm"},
            {"id": "ans", "type": "answer", "config": {"text": "{{#llm.text#}}"}},
        ],
        [("start", "llm"), ("llm", "ans")],
    )
    return engine_harness(graph, scripts={"llm": script})


async def test_outputs_and_streamed_text_are_replaced_before_they_go_anywhere() -> None:
    async def script(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        ctx.stream_text(f"前{LONE}")
        ctx.stream_text(f"后{NUL}")
        return NodeOutcome(status="succeeded", outputs={"text": f"前{LONE}后{NUL}"})

    harness = _chat(script)
    result = await harness.run()

    shown = f"前{SHOWN}后{SHOWN}"
    assert (result.status, result.answer) == (RunStatus.SUCCEEDED, shown)
    assert harness.steps.of("llm").output == {"text": shown}
    assert "".join(text for _, text in await harness.deltas()) == shown


@pytest.mark.parametrize("raised", [False, True])
async def test_error_messages_are_replaced_too(raised: bool) -> None:
    code, message = RunErrorCode.CODE_FAILED, f"出错{NUL}{LONE}"

    async def script(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        if raised:
            raise NodeExecutionError(code, message)
        return failed(code, message)

    harness = _chat(script)
    result = await harness.run()

    assert result.error == NodeError(code, f"出错{SHOWN}{SHOWN}")
    assert harness.steps.of("llm").error_message == f"出错{SHOWN}{SHOWN}"
