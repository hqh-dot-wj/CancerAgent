"""带工具的智能体节点：函数列表、一轮里的多个调用、确认暂停与恢复、失败的处理、上限和用量。

对应 docs/design/agent-v1.md 第 7、15.1、26 节，架构文档 9.4。技能的三个函数见
test_runtime_harness_skills.py。
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from app.agent.dsl import AGENT_HARNESS, SKILL_HARNESS, NodeType
from app.model_hub.domain import (
    CanonicalMessage,
    ChatRequest,
    ChatResponse,
    ImagePart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
    ToolSpec,
)
from app.runtime.engine.context import (
    NodeOutcome,
    PlannedNode,
    Resolution,
    ResumeInput,
    StepUsage,
)
from app.runtime.engine.events import (
    PendingTool,
    RunEventName,
    ToolCallData,
    ToolConfirmationItem,
    ToolResultData,
)
from app.runtime.enums import RunErrorCode
from app.runtime.harness.calls import CallLog
from app.runtime.harness.loop_state import LoopState, PendingCall, message_state
from app.runtime.harness.prompting import tool_result_block
from app.runtime.nodes.agent import AgentExecutor
from app.runtime.tool_calls import Invocation
from app.toolhub.service import ToolCallResult
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.runtime_fakes import FakeNodeContext, run_meta
from tests.helpers.runtime_harness_fakes import node, routed_response
from tests.helpers.runtime_tool_fakes import (
    RecordingToolhub,
    StaleToolhub,
    failed_result,
    function_name,
    recorded,
    round_trip,
)
from tests.helpers.toolhub_fakes import operation, tool_result

pytestmark = pytest.mark.unit

QUESTION = "帮我退掉订单"
BINDING = "bind_crm"
SEARCH, REFUND, ARCHIVED = "search", "refund", "archived"
SEARCH_FN = function_name(BINDING, SEARCH)
REFUND_FN = function_name(BINDING, REFUND)
BASE: dict[str, Any] = {
    "model": {"model_or_route": "route_main"},
    "system_prompt": "你是客服",
    "query": "{{#sys.query#}}",
    "tool_binding_ids": [BINDING],
}


@pytest.fixture(autouse=True, params=[AGENT_HARNESS, SKILL_HARNESS])
def harness(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """没绑技能时两个版本一样：每个用例对两个版本各跑一遍。"""
    version: str = request.param
    monkeypatch.setitem(BASE, "harness", version)
    return version


def _call(call_id: str, name: str, arguments: dict[str, Any] | str | None = None) -> ToolCallPart:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments or {})
    return ToolCallPart(id=call_id, name=name, arguments_json=raw)


def _search(call_id: str, q: str = "订单") -> ToolCallPart:
    return _call(call_id, SEARCH_FN, {"q": q})


def _refund(call_id: str, order_id: str = "o_1") -> ToolCallPart:
    return _call(call_id, REFUND_FN, {"order_id": order_id})


def _turn(*calls: ToolCallPart, text: str = "", tokens_in: int = 10) -> ChatResponse:
    return routed_response(
        text, tool_calls=calls, finish_reason="tool_calls", tokens_in=tokens_in, tokens_out=2
    )


def _answer(text: str, tokens_in: int = 30) -> ChatResponse:
    return routed_response(text, tokens_in=tokens_in, tokens_out=5)


def _hub(*responses: ChatResponse) -> FakeModelHub:
    queue = list(responses)
    return FakeModelHub(chat_handler=lambda _request: queue.pop(0))


def _toolhub(**results: ToolCallResult) -> RecordingToolhub:
    ops = (operation(BINDING, SEARCH), operation(BINDING, REFUND, side_effect=True))
    return RecordingToolhub(
        bindings={BINDING: ops},
        results={(BINDING, name): result for name, result in results.items()},
    )


def _ctx(
    hub: FakeModelHub, toolhub: Any, *, confirm: tuple[str, ...] = (), **extra: Any
) -> FakeNodeContext:
    """快照里记了 search、refund、archived；refund 由现在的定义（有副作用）要求确认。"""
    bindings = recorded(BINDING, (SEARCH, REFUND, ARCHIVED), confirm=confirm)
    ctx = FakeNodeContext(
        meta=run_meta(bindings=bindings),
        model_hub=hub,
        toolhub=toolhub,
        node_id="agent",
        node_path="agent",
        **extra,
    )
    return ctx.set("sys", "query", QUESTION)


def _node(**config: Any) -> PlannedNode:
    return node(NodeType.AGENT, {**BASE, **config})


async def _run(ctx: FakeNodeContext, **config: Any) -> NodeOutcome:
    return await AgentExecutor().run(_node(**config), ctx)


async def _resume(
    ctx: FakeNodeContext, paused: NodeOutcome, *resolutions: Resolution, **config: Any
) -> NodeOutcome:
    """resume_data 经 JSON 存取一遍再交回，同存进 run.state、在另一个进程里恢复。"""
    resumed = ResumeInput(data=round_trip(paused.resume_data), resolutions=resolutions)
    return await AgentExecutor().resume(_node(**config), ctx, resumed)


def _resolutions(paused: NodeOutcome, *approved: bool) -> tuple[Resolution, ...]:
    pairs = zip(paused.pending, approved, strict=True)
    return tuple(Resolution(item_id=item.item_id, approved=ok) for item, ok in pairs)


def _results(request: ChatRequest) -> list[ToolResultPart]:
    """请求末尾那一轮交回的工具结果，按顺序。"""
    parts: list[ToolResultPart] = []
    for message in reversed(request.messages):
        if message.role != "tool":
            break
        (part,) = message.parts
        assert isinstance(part, ToolResultPart)
        parts.insert(0, part)
    return parts


def _tool_events(ctx: FakeNodeContext) -> list[tuple[str, str, str | None]]:
    """(事件, call_id, tool.result 的 status)。"""
    events: list[tuple[str, str, str | None]] = []
    for name, data in ctx.events:
        if isinstance(data, ToolCallData):
            events.append((name.value, data.call_id, None))
        elif isinstance(data, ToolResultData):
            events.append((name.value, data.call_id, data.status))
    return events


def _pending_tools(outcome: NodeOutcome) -> list[PendingTool]:
    tools: list[PendingTool] = []
    for item in outcome.pending:
        assert isinstance(item, ToolConfirmationItem)
        tools.append(item.tool)
    return tools


def _records(outcome: NodeOutcome) -> list[tuple[str, str, str]]:
    assert outcome.detail is not None
    return [
        (item["call_id"], item["function_name"], item["status"])
        for item in outcome.detail["tool_calls"]
    ]


# ---------------------------------------------------------------- 函数列表


async def test_functions_come_from_the_snapshot_and_the_current_definitions() -> None:
    hub = _hub(_answer("好的"))
    toolhub = _toolhub()
    plain = replace(operation(BINDING, SEARCH), description="")
    toolhub.bindings[BINDING] = (plain, operation(BINDING, REFUND, side_effect=True))
    ctx = _ctx(hub, toolhub)
    outcome = await _run(ctx, tool_binding_ids=[BINDING, BINDING])
    assert outcome.status == "succeeded"
    # archived 记在快照里、现在不可调用（搭建者从绑定里去掉了）：模型少一个函数，不算失败
    assert toolhub.described == [("agent_test", (BINDING,))]
    (request,) = hub.chat_calls
    assert request.tools == (
        ToolSpec(
            name=SEARCH_FN, description=SEARCH, input_schema={"type": "object", "properties": {}}
        ),
        ToolSpec(
            name=REFUND_FN,
            description="refund 的说明",
            input_schema={"type": "object", "properties": {}},
        ),
    )
    assert outcome.detail is not None
    assert "tool_calls" not in outcome.detail


async def test_bindings_missing_from_the_snapshot_fail_the_node() -> None:
    hub = _hub(_answer("好的"))
    # 快照里一个绑定都没有；默认的 UnusedToolhub 被调到就报错
    ctx = FakeNodeContext(model_hub=hub, node_id="agent").set("sys", "query", QUESTION)
    outcome = await _run(ctx, tool_binding_ids=[BINDING, "bind_gone"])
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.TOOL_UNAVAILABLE
    assert "bind_crm、bind_gone" in outcome.error.message
    assert hub.chat_calls == []
    assert outcome.usage is None
    assert outcome.detail is not None
    assert outcome.detail["steps"] == []


async def test_agents_without_bindings_do_not_touch_toolhub() -> None:
    hub = _hub(_answer("好的"))
    ctx = FakeNodeContext(model_hub=hub, node_id="agent").set("sys", "query", QUESTION)
    outcome = await _run(ctx, tool_binding_ids=[])
    assert outcome.status == "succeeded"
    assert hub.chat_calls[0].tools == ()


# ---------------------------------------------------------------- 不需要确认的调用


async def test_calls_run_in_order_and_their_results_go_back_to_the_model() -> None:
    hub = _hub(
        _turn(_search("c1", "台灯"), _search("c2", "台扇"), text="我查一下。"), _answer("有两款。")
    )
    toolhub = _toolhub(**{SEARCH: tool_result("找到 1 条", data={"total": 1})})
    ctx = _ctx(hub, toolhub)
    outcome = await _run(ctx)
    assert outcome.status == "succeeded"
    assert outcome.outputs["text"] == "我查一下。有两款。"
    assert [call[2] for call in toolhub.calls] == [{"q": "台灯"}, {"q": "台扇"}]
    assert [call[3].call_id for call in toolhub.calls] == ["c1", "c2"]
    second = hub.chat_calls[1]
    assert second.messages[-3].role == "assistant"
    assert [(part.tool_call_id, part.name, part.is_error) for part in _results(second)] == [
        ("c1", SEARCH_FN, False),
        ("c2", SEARCH_FN, False),
    ]
    assert _results(second)[0].content == tool_result_block(SEARCH_FN, "找到 1 条")
    assert _tool_events(ctx) == [
        ("tool.call", "c1", None),
        ("tool.result", "c1", "succeeded"),
        ("tool.call", "c2", None),
        ("tool.result", "c2", "succeeded"),
    ]
    (first_call, *_) = ctx.emitted(RunEventName.TOOL_CALL)
    assert isinstance(first_call, ToolCallData)
    assert (first_call.binding_id, first_call.operation) == (BINDING, SEARCH)
    assert first_call.arguments_preview == {"q": "台灯"}
    assert _records(outcome) == [("c1", SEARCH_FN, "succeeded"), ("c2", SEARCH_FN, "succeeded")]
    assert outcome.detail is not None
    assert outcome.detail["steps"][0]["tool_calls"] == [
        {"id": "c1", "name": SEARCH_FN},
        {"id": "c2", "name": SEARCH_FN},
    ]
    assert outcome.usage is not None
    assert (outcome.usage.input_tokens, outcome.usage.output_tokens) == (40, 7)


async def test_structured_only_results_are_given_as_json() -> None:
    hub = _hub(_turn(_search("c1")), _answer("好"))
    ctx = _ctx(hub, _toolhub(**{SEARCH: tool_result("", data={"total": 0})}))
    await _run(ctx)
    (part,) = _results(hub.chat_calls[1])
    assert part.content == tool_result_block(SEARCH_FN, '{"total":0}')


@pytest.mark.parametrize(
    ("result", "code", "status"),
    [
        (
            failed_result("TOOL_ARGUMENTS_INVALID", message="缺少 q"),
            "TOOL_ARGUMENTS_INVALID",
            "failed",
        ),
        (failed_result("TOOL_FAILED", text="上游返回 500"), "TOOL_FAILED", "failed"),
        (failed_result(None, status="timeout"), "TOOL_TIMEOUT", "timeout"),
    ],
)
async def test_soft_failures_are_returned_to_the_model(
    result: ToolCallResult, code: str, status: str
) -> None:
    hub = _hub(_turn(_search("c1")), _answer("换个办法"))
    ctx = _ctx(hub, _toolhub(**{SEARCH: result}))
    outcome = await _run(ctx)
    assert outcome.status == "succeeded"
    (part,) = _results(hub.chat_calls[1])
    assert part.is_error
    assert f"调用失败（{code}）" in part.content
    assert _tool_events(ctx)[-1] == ("tool.result", "c1", status)
    assert outcome.detail is not None
    (item,) = outcome.detail["tool_calls"]
    assert (item["status"], item["error"]["code"]) == (status, code)


@pytest.mark.parametrize(
    "code", ["TOOL_UNAVAILABLE", "REPUBLISH_REQUIRED", "HTTP_TARGET_NOT_ALLOWED"]
)
async def test_fatal_failures_fail_the_node_before_anything_waits_for_confirmation(
    code: str,
) -> None:
    hub = _hub(_turn(_refund("c1"), _search("c2"), _search("c3")))
    toolhub = _toolhub(**{SEARCH: failed_result(code)})
    ctx = _ctx(hub, toolhub)
    outcome = await _run(ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode(code)
    assert len(toolhub.calls) == 1
    # 要确认的 c1 还没记待处理项，也没发 tool.call：不会留下没有结果的调用
    assert _tool_events(ctx) == [("tool.call", "c2", None), ("tool.result", "c2", "failed")]
    assert _records(outcome) == [("c2", SEARCH_FN, "failed")]
    assert outcome.usage is not None
    assert outcome.usage.input_tokens == 10
    assert outcome.pending == ()


@pytest.mark.parametrize("raw", ["{oops", "[1, 2]", '"text"'])
async def test_arguments_that_are_not_json_objects_are_returned_without_calling(raw: str) -> None:
    hub = _hub(_turn(_call("c1", SEARCH_FN, raw), _call("c2", REFUND_FN, raw)), _answer("我改一下"))
    toolhub = _toolhub()
    ctx = _ctx(hub, toolhub)
    outcome = await _run(ctx)
    # 要确认的 refund 参数不对，也直接交回，不让用户确认一个发不出去的调用
    assert outcome.status == "succeeded"
    assert toolhub.calls == []
    results = _results(hub.chat_calls[1])
    assert [(part.is_error, "TOOL_ARGUMENTS_INVALID" in part.content) for part in results] == [
        (True, True),
        (True, True),
    ]
    calls = ctx.emitted(RunEventName.TOOL_CALL)
    assert all(isinstance(event, ToolCallData) for event in calls)
    assert [event.arguments_preview for event in calls if isinstance(event, ToolCallData)] == [
        raw,
        raw,
    ]
    assert _records(outcome) == [("c1", SEARCH_FN, "failed"), ("c2", REFUND_FN, "failed")]


def _sent_again(request: ChatRequest) -> dict[str, Any]:
    """再调一次模型时带的对话：和 resume_data 一样，编不出来就过不了 round_trip。"""
    return round_trip({"messages": [message_state(message) for message in request.messages]})


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        (r'{"q": "a\u0000b"}', r"参数 q 里有 NUL 字符（\u0000），不能调用"),
        (r'{"q": {"k": ["\ud83d"]}}', r"参数 q 里有孤立的代理字符（\ud83d），不能调用"),
        ('{"q": "\ud83d"}', r"参数 q 里有孤立的代理字符（\ud83d），不能调用"),
        ('{"a": ' * 100 + "1" + "}" * 100, "参数嵌套超过 64 层，不能调用"),
    ],
)
async def test_arguments_that_cannot_be_stored_go_back_to_the_model(raw: str, problem: str) -> None:
    """不调用、不请用户确认；说明交得回去，后面还能照常暂停。"""
    hub = _hub(
        _turn(_call("c1", SEARCH_FN, raw), _call("c2", REFUND_FN, raw)), _turn(_refund("c3"))
    )
    toolhub = _toolhub()
    ctx = _ctx(hub, toolhub)
    outcome = await _run(ctx)
    assert outcome.status == "paused"
    assert (toolhub.calls, [tool.arguments for tool in _pending_tools(outcome)]) == (
        [],
        [{"order_id": "o_1"}],
    )
    for part in _results(hub.chat_calls[1]):
        assert part.is_error
        assert f"调用失败（TOOL_ARGUMENTS_INVALID）：{problem}" in part.content
    calls = ctx.emitted(RunEventName.TOOL_CALL)
    # 事件和详情里是模型给的原文，存不下的字符除外
    shown = raw.replace("\ud83d", "\ufffd")
    assert [getattr(event, "arguments_preview", None) for event in calls[:2]] == [shown, shown]
    assert _records(outcome)[:2] == [("c1", SEARCH_FN, "failed"), ("c2", REFUND_FN, "failed")]
    assert _sent_again(hub.chat_calls[1])
    assert round_trip(outcome.resume_data)
    assert round_trip(outcome.detail)


@pytest.mark.parametrize("failed", [False, True])
async def test_results_that_cannot_be_stored_are_replaced(failed: bool) -> None:
    """同一轮里有要确认的：结果跟着存进暂停的现场。"""
    text = "找到\x00\ud83d"
    result = failed_result("TOOL_FAILED", text=text, message=text) if failed else tool_result(text)
    hub = _hub(_turn(_search("c1"), _refund("c2")), _answer("好"))
    toolhub = _toolhub(**{SEARCH: result})
    ctx = _ctx(hub, toolhub)
    paused = await _run(ctx)
    assert paused.status == "paused"
    assert round_trip(paused.detail)
    (reported,) = ctx.emitted(RunEventName.TOOL_RESULT)
    assert isinstance(reported, ToolResultData)
    assert "找到\ufffd\ufffd" in str(reported.result_preview)
    await _resume(_ctx(hub, toolhub), paused, *_resolutions(paused, True))
    assert "找到\ufffd\ufffd" in _results(hub.chat_calls[1])[0].content
    assert _sent_again(hub.chat_calls[1])


async def test_structured_results_that_cannot_be_stored_are_replaced() -> None:
    hub = _hub(_turn(_search("c1")), _answer("好"))
    ctx = _ctx(hub, _toolhub(**{SEARCH: tool_result("", data={"k\x00": ["\ud83d"]})}))
    outcome = await _run(ctx)
    content = tool_result_block(SEARCH_FN, '{"k\ufffd":["\ufffd"]}')
    assert _results(hub.chat_calls[1])[0].content == content
    assert round_trip(outcome.detail)


async def test_confirmed_calls_are_validated_before_asking() -> None:
    """要确认的调用先按输入结构校验：不合法的交回模型修正，不请用户确认。"""
    schema = {
        "type": "object",
        "properties": {"order_id": {"type": "string"}},
        "required": ["order_id"],
    }
    ops = (
        operation(BINDING, SEARCH),
        operation(BINDING, REFUND, side_effect=True, input_schema=schema),
    )
    toolhub = RecordingToolhub(bindings={BINDING: ops})
    hub = _hub(_turn(_call("c1", REFUND_FN, {"order": 1})), _answer("我补上订单号"))
    ctx = _ctx(hub, toolhub)
    outcome = await _run(ctx)
    assert outcome.status == "succeeded"
    assert outcome.pending == ()
    assert toolhub.calls == []
    (result,) = _results(hub.chat_calls[1])
    assert result.is_error
    assert "TOOL_ARGUMENTS_INVALID" in result.content
    assert "order_id" in result.content
    assert _tool_events(ctx) == [("tool.call", "c1", None), ("tool.result", "c1", "failed")]
    assert _records(outcome) == [("c1", REFUND_FN, "failed")]


async def test_empty_arguments_mean_no_arguments() -> None:
    hub = _hub(_turn(_call("c1", SEARCH_FN, "")), _answer("好"))
    toolhub = _toolhub()
    await _run(_ctx(hub, toolhub))
    assert toolhub.calls[0][2] == {}


async def test_unknown_functions_keep_the_old_behavior() -> None:
    hub = _hub(_turn(_call("c1", "lookup")), _answer("好"))
    ctx = _ctx(hub, _toolhub())
    outcome = await _run(ctx)
    (part,) = _results(hub.chat_calls[1])
    assert (part.tool_call_id, part.is_error) == ("c1", True)
    assert "没有名为 lookup 的函数" in part.content
    assert _tool_events(ctx) == []
    assert outcome.detail is not None
    assert "tool_calls" not in outcome.detail


async def test_repeated_or_missing_call_ids_are_made_unique_within_the_node() -> None:
    # 有的适配器每轮都从 call_0 编起，或者不给 id
    hub = _hub(_turn(_search("call_0")), _turn(_search("call_0"), _search("")), _answer("好"))
    toolhub = _toolhub()
    ctx = _ctx(hub, toolhub)
    outcome = await _run(ctx)
    ids = [call[3].call_id for call in toolhub.calls]
    assert ids == ["call_0", "call_0#2", "call"]
    assert len({call[3].idempotency_key for call in toolhub.calls}) == len(ids)
    assert [part.tool_call_id for part in _results(hub.chat_calls[2])] == ["call_0", ""]
    assert [event[1] for event in _tool_events(ctx)] == [
        "call_0",
        "call_0",
        "call_0#2",
        "call_0#2",
        "call",
        "call",
    ]
    assert [item[0] for item in _records(outcome)] == ids


# ---------------------------------------------------------------- 确认、暂停与恢复


async def _mixed_pause(
    **extra: Any,
) -> tuple[FakeModelHub, RecordingToolhub, NodeOutcome, FakeNodeContext]:
    hub = _hub(
        _turn(_refund("c1", "o_1"), _search("c2"), _refund("c3", "o_2"), text="我先处理。"),
        _answer("已退 o_1。"),
    )
    toolhub = _toolhub(**{SEARCH: tool_result("找到 2 条"), REFUND: tool_result("已退款")})
    ctx = _ctx(hub, toolhub, **extra)
    return hub, toolhub, await _run(ctx), ctx


async def test_a_turn_with_confirmations_pauses_after_the_other_calls() -> None:
    _, toolhub, outcome, ctx = await _mixed_pause()
    assert outcome.status == "paused"
    assert [call[1] for call in toolhub.calls] == [SEARCH]
    tools = _pending_tools(outcome)
    assert [tool.arguments for tool in tools] == [
        {"order_id": "o_1"},
        {"order_id": "o_2"},
    ]
    assert [tool.side_effect for tool in tools] == [True, True]
    assert _tool_events(ctx) == [
        ("tool.call", "c2", None),
        ("tool.result", "c2", "succeeded"),
        ("tool.call", "c1", None),
        ("tool.call", "c3", None),
    ]
    assert _records(outcome) == [
        ("c2", SEARCH_FN, "succeeded"),
        ("c1", REFUND_FN, "pending"),
        ("c3", REFUND_FN, "pending"),
    ]
    assert outcome.usage == StepUsage(input_tokens=10, output_tokens=2, models=("mdl_main",))
    assert len(ctx.charged) == 1
    assert outcome.resume_data is not None
    assert round_trip(outcome.resume_data) == outcome.resume_data


async def test_resume_settles_the_turn_and_continues_the_loop() -> None:
    hub, toolhub, paused, _ = await _mixed_pause()
    ctx = _ctx(hub, toolhub)
    outcome = await _resume(ctx, paused, *_resolutions(paused, True, False))
    assert outcome.status == "succeeded"
    assert outcome.outputs["text"] == "我先处理。已退 o_1。"
    assert [(call[1], call[2]) for call in toolhub.calls] == [
        (SEARCH, {"q": "订单"}),
        (REFUND, {"order_id": "o_1"}),
    ]
    assert [(call[3].call_id, call[3].confirmed) for call in toolhub.calls] == [
        ("c2", False),
        ("c1", True),
    ]
    second = hub.chat_calls[1]
    assert second.tools == hub.chat_calls[0].tools
    results = _results(second)
    assert [(part.tool_call_id, part.is_error) for part in results] == [
        ("c1", False),
        ("c2", False),
        ("c3", True),
    ]
    assert results[0].content == tool_result_block(REFUND_FN, "已退款")
    assert "用户拒绝了这次调用，没有执行" in results[2].content
    assert _tool_events(ctx) == [
        ("tool.result", "c1", "succeeded"),
        ("tool.result", "c3", "rejected"),
    ]
    assert _records(outcome) == [
        ("c2", SEARCH_FN, "succeeded"),
        ("c1", REFUND_FN, "succeeded"),
        ("c3", REFUND_FN, "rejected"),
    ]
    # 用量：恢复后只把新调的那一次计入整次运行，步骤的合计含暂停前的
    assert [(usage.input_tokens, usage.output_tokens) for usage in ctx.charged] == [(30, 5)]
    assert outcome.usage is not None
    assert (outcome.usage.input_tokens, outcome.usage.output_tokens) == (40, 7)
    assert outcome.detail is not None
    assert len(outcome.detail["steps"]) == 2


async def test_confirmation_timeouts_are_returned_to_the_model() -> None:
    hub = _hub(_turn(_refund("c1")), _answer("等你确认后再退"))
    toolhub = _toolhub()
    paused = await _run(_ctx(hub, toolhub))
    (item,) = paused.pending
    ctx = _ctx(hub, toolhub)
    outcome = await _resume(ctx, paused, Resolution(item_id=item.item_id, timed_out=True))
    assert outcome.status == "succeeded"
    assert toolhub.calls == []
    (part,) = _results(hub.chat_calls[1])
    assert part.is_error
    assert "等待确认超时，没有执行" in part.content
    assert _tool_events(ctx) == [("tool.result", "c1", "rejected")]


async def test_snapshot_policy_alone_requires_confirmation() -> None:
    hub = _hub(_turn(_search("c1")))
    toolhub = _toolhub()
    outcome = await _run(_ctx(hub, toolhub, confirm=(SEARCH,)))
    assert outcome.status == "paused"
    assert toolhub.calls == []


async def test_the_loop_can_pause_again_after_resuming() -> None:
    hub = _hub(
        _turn(_refund("c1", "o_1"), text="一"),
        _turn(_refund("c2", "o_2"), text="二"),
        _answer("三"),
    )
    toolhub = _toolhub()
    first = await _run(_ctx(hub, toolhub))
    ctx = _ctx(hub, toolhub)
    second = await _resume(ctx, first, *_resolutions(first, True))
    assert second.status == "paused"
    assert _records(second) == [("c1", REFUND_FN, "succeeded"), ("c2", REFUND_FN, "pending")]
    assert second.usage is not None
    assert second.usage.input_tokens == 20
    assert _tool_events(ctx) == [("tool.result", "c1", "succeeded"), ("tool.call", "c2", None)]
    last_ctx = _ctx(hub, toolhub)
    done = await _resume(last_ctx, second, *_resolutions(second, True))
    assert done.status == "succeeded"
    assert done.outputs["text"] == "一二三"
    assert [call[2] for call in toolhub.calls] == [{"order_id": "o_1"}, {"order_id": "o_2"}]
    assert done.usage is not None
    assert (done.usage.input_tokens, done.usage.output_tokens) == (50, 9)
    assert [usage.input_tokens for usage in last_ctx.charged] == [30]
    assert done.detail is not None
    assert len(done.detail["steps"]) == 3


async def test_fatal_failures_after_resuming_fail_the_node() -> None:
    hub = _hub(_turn(_refund("c1")))
    toolhub = _toolhub(**{REFUND: failed_result("REPUBLISH_REQUIRED")})
    paused = await _run(_ctx(hub, toolhub))
    outcome = await _resume(_ctx(hub, toolhub), paused, *_resolutions(paused, True))
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.REPUBLISH_REQUIRED
    assert _records(outcome) == [("c1", REFUND_FN, "failed")]
    assert outcome.usage is not None
    assert outcome.usage.input_tokens == 10


async def test_streaming_continues_after_resuming() -> None:
    hub, toolhub, paused, first = await _mixed_pause(streaming=True)
    ctx = _ctx(hub, toolhub, streaming=True)
    await _resume(ctx, paused, *_resolutions(paused, True, True))
    assert "".join(first.streamed) == "我先处理。"
    assert "".join(ctx.streamed) == "已退 o_1。"
    assert len(hub.stream_calls) == len(hub.chat_calls) == 2


async def test_resolutions_that_do_not_match_are_an_engine_error() -> None:
    hub, toolhub, paused, _ = await _mixed_pause()
    with pytest.raises(RuntimeError, match="个数"):
        await _resume(_ctx(hub, toolhub), paused, *_resolutions(paused, True, True)[:1])


# ---------------------------------------------------------------- 取完函数列表以后，定义变了


def _changed(*described: Any, now: Any) -> StaleToolhub:
    """函数列表说 search 不用确认，调用按 now 把关；之后的描述按 described、最后按 now 给。"""
    refund = operation(BINDING, REFUND, side_effect=True)
    stale = [operation(BINDING, SEARCH), *described]
    return StaleToolhub(
        bindings={BINDING: (now, refund)},
        stale_bindings=[{BINDING: () if item is None else (item, refund)} for item in stale],
        results={(BINDING, SEARCH): tool_result("找到 2 条")},
    )


async def test_calls_that_now_need_confirmation_join_the_pause_at_the_end_of_the_turn() -> None:
    now = replace(operation(BINDING, SEARCH, side_effect=True), title="查询并锁定")
    toolhub = _changed(now=now)
    hub = _hub(_turn(_search("c1"), _refund("c2"), _call("c3", "lookup")), _answer("好了。"))
    ctx = _ctx(hub, toolhub)
    paused = await _run(ctx)
    assert paused.status == "paused"
    assert (toolhub.unconfirmed, toolhub.calls) == ([(BINDING, SEARCH)], [])
    # 卡片用现在的描述；c1 的 tool.call 已经发过，不再发，也没有 tool.result
    tools = _pending_tools(paused)
    assert [(tool.title, tool.side_effect, tool.arguments) for tool in tools] == [
        ("查询并锁定", True, {"q": "订单"}),
        (REFUND, True, {"order_id": "o_1"}),
    ]
    assert _tool_events(ctx) == [("tool.call", "c1", None), ("tool.call", "c2", None)]
    assert _records(paused) == [("c1", SEARCH_FN, "pending"), ("c2", REFUND_FN, "pending")]

    second = _ctx(hub, toolhub)
    outcome = await _resume(second, paused, *_resolutions(paused, True, False))
    assert outcome.outputs["text"] == "好了。"
    assert [(call[1], call[3].confirmed) for call in toolhub.calls] == [(SEARCH, True)]
    results = _results(hub.chat_calls[1])
    assert [(part.tool_call_id, part.is_error) for part in results] == [
        ("c1", False),
        ("c2", True),
        ("c3", True),
    ]
    assert _tool_events(second) == [
        ("tool.result", "c1", "succeeded"),
        ("tool.result", "c2", "rejected"),
    ]


async def test_later_calls_of_the_turn_still_run_before_the_pause() -> None:
    now = operation(BINDING, SEARCH, side_effect=True)
    toolhub = _changed(now=now)
    toolhub.bindings[BINDING] = (now, operation(BINDING, REFUND))
    toolhub.stale_bindings[0] = {BINDING: (operation(BINDING, SEARCH), operation(BINDING, REFUND))}
    hub = _hub(_turn(_search("c1"), _refund("c2")))
    paused = await _run(_ctx(hub, toolhub))
    assert paused.status == "paused"
    assert [call[1] for call in toolhub.calls] == [REFUND]
    assert _records(paused) == [("c2", REFUND_FN, "succeeded"), ("c1", SEARCH_FN, "pending")]


async def test_arguments_are_checked_again_against_the_new_definition() -> None:
    """不合新的输入结构：交回模型改，不请用户确认。"""
    schema = {"type": "object", "required": ["order_id"]}
    now = operation(BINDING, SEARCH, side_effect=True, input_schema=schema)
    toolhub = _changed(now=now)
    hub = _hub(_turn(_search("c1")), _answer("我改一下"))
    ctx = _ctx(hub, toolhub)
    outcome = await _run(ctx)
    assert (outcome.status, outcome.pending, toolhub.calls) == ("succeeded", (), [])
    (part,) = _results(hub.chat_calls[1])
    assert part.is_error
    assert "TOOL_ARGUMENTS_INVALID" in part.content
    assert "order_id" in part.content
    assert _tool_events(ctx) == [("tool.call", "c1", None), ("tool.result", "c1", "failed")]
    assert _records(outcome) == [("c1", SEARCH_FN, "failed")]


async def test_operations_that_are_gone_by_then_fail_the_node() -> None:
    toolhub = _changed(None, now=operation(BINDING, SEARCH, side_effect=True))
    ctx = _ctx(_hub(_turn(_search("c1"), _refund("c2"))), toolhub)
    outcome = await _run(ctx)
    assert (outcome.status, outcome.pending) == ("failed", ())
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.TOOL_UNAVAILABLE
    assert _tool_events(ctx) == [("tool.call", "c1", None), ("tool.result", "c1", "failed")]
    assert _records(outcome) == [("c1", SEARCH_FN, "failed")]


# ---------------------------------------------------------------- 上限


async def test_steps_keep_counting_across_a_pause() -> None:
    hub = _hub(_turn(_refund("c1")), _turn(_search("c2")))
    toolhub = _toolhub()
    paused = await _run(_ctx(hub, toolhub), limits={"max_steps": 2})
    outcome = await _resume(
        _ctx(hub, toolhub), paused, *_resolutions(paused, True), limits={"max_steps": 2}
    )
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.STEP_LIMIT_EXCEEDED
    assert "2 步" in outcome.error.message
    assert outcome.usage is not None
    assert outcome.usage.input_tokens == 20
    assert outcome.detail is not None
    assert len(outcome.detail["steps"]) == 2
    # 最后一步要调的 search 不再执行：结果没有机会交回模型
    assert [call[1] for call in toolhub.calls] == [REFUND]
    assert _records(outcome) == [("c1", REFUND_FN, "succeeded")]


async def test_the_last_step_does_not_ask_for_confirmation() -> None:
    hub = _hub(_turn(_search("c1")), _turn(_refund("c2")))
    toolhub = _toolhub()
    ctx = _ctx(hub, toolhub)
    outcome = await _run(ctx, limits={"max_steps": 2})
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.STEP_LIMIT_EXCEEDED
    assert outcome.pending == ()
    assert [call[1] for call in toolhub.calls] == [SEARCH]
    assert _tool_events(ctx) == [("tool.call", "c1", None), ("tool.result", "c1", "succeeded")]


async def test_tool_calls_keep_counting_across_a_pause() -> None:
    hub = _hub(_turn(_refund("c1")), _turn(_search("c2"), _search("c3")))
    toolhub = _toolhub()
    limits = {"max_tool_calls": 2}
    paused = await _run(_ctx(hub, toolhub), limits=limits)
    outcome = await _resume(_ctx(hub, toolhub), paused, *_resolutions(paused, True), limits=limits)
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.STEP_LIMIT_EXCEEDED
    assert "2 次" in outcome.error.message
    assert [call[1] for call in toolhub.calls] == [REFUND]


# ---------------------------------------------------------------- 暂停时交出的状态


def test_loop_state_survives_a_json_round_trip() -> None:
    call = Invocation("c2#2", BINDING, REFUND, {"order_id": "o_1"}, function_name=REFUND_FN)
    state = LoopState(
        messages=[
            CanonicalMessage.system("系统"),
            CanonicalMessage(
                role="user",
                parts=(
                    TextPart("问题", cache_ephemeral=True),
                    ImagePart(url="https://img.example/a.png", mime_type="image/jpeg"),
                ),
            ),
            CanonicalMessage(
                role="assistant",
                parts=(
                    ThinkingPart("想一想", signature="sig", provider_protocol="anthropic"),
                    TextPart("我查一下"),
                    ToolCallPart("c1", SEARCH_FN, '{"q": "x"}', thought_signature="ts"),
                ),
            ),
            CanonicalMessage(role="tool", parts=(ToolResultPart("c1", SEARCH_FN, "结果", True),)),
        ],
        steps=2,
        calls=3,
        texts=["一", "二"],
        citations=[{"index": 1, "document_name": "手册"}],
        facts={"history_turns": 1, "retrieval": {"hits": 2}},
        log=CallLog(
            steps=[{"model": "mdl_main", "tool_calls": [{"id": "c1", "name": SEARCH_FN}]}],
            total=StepUsage(input_tokens=10, output_tokens=2, cost_cny=0.5, models=("a", "b")),
        ),
        records=[{"call_id": "c1", "status": "succeeded"}],
        turn=[
            CanonicalMessage(role="tool", parts=(ToolResultPart("c1", SEARCH_FN, "r"),)),
            PendingCall(item_id="item_refund", tool_call_id="c2", call=call, record=0),
        ],
    )
    restored = LoopState.from_state(round_trip(state.to_state()))
    assert restored == state


def test_empty_loop_state_round_trips() -> None:
    state = LoopState()
    assert LoopState.from_state(round_trip(state.to_state())) == state
