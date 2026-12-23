"""智能体工具：函数列表、调用子运行、交回的结果、事件和详情、用量（第 28.1、28.5 节）。"""

from __future__ import annotations

import json
from typing import Any, Literal

import pytest

from app.agent.dsl import AGENT_HARNESS, SKILL_HARNESS, FieldDecl, NodeType, VarType
from app.agent.dsl.types import ConstValue
from app.agent.enums import AgentKind
from app.agent.service import AgentIo
from app.model_hub.domain import ChatRequest, ChatResponse, ToolCallPart, ToolResultPart
from app.runtime.engine.context import (
    AgentCall,
    AgentCallResult,
    NodeError,
    NodeExecutionError,
    NodeOutcome,
    StepUsage,
)
from app.runtime.engine.events import RunEventName, ToolCallData, ToolResultData
from app.runtime.enums import RunErrorCode
from app.runtime.harness.agent_tools import AgentFunction, parameters_schema
from app.runtime.harness.prompting import tool_result_block
from app.runtime.harness.tools import NO_FUNCTIONS
from app.runtime.nodes.agent import AgentExecutor
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.runtime_fakes import FakeNodeContext, run_meta
from tests.helpers.runtime_harness_fakes import node, routed_response
from tests.helpers.runtime_tool_fakes import round_trip

pytestmark = pytest.mark.unit

TASK_AGENT, CHAT_AGENT = "agt_report", "agt_hr"
TASK_VERSION, CHAT_VERSION = "ver_report", "ver_hr"
CHILD = "01940000-0000-7000-8000-0000000000c1"
CHILD_USAGE = StepUsage(input_tokens=200, output_tokens=40, cost_cny=0.05)
TASK_IO = AgentIo(
    agent_id=TASK_AGENT,
    version_id=TASK_VERSION,
    name="周报生成",
    description="按主题写一份周报",
    kind=AgentKind.TASK,
    inputs=(
        FieldDecl(name="topic", type=VarType.STRING, label="主题", required=True),
        FieldDecl(name="tone", type=VarType.STRING, options=["正式", "轻松"], max_length=4),
        FieldDecl(name="pages", type=VarType.NUMBER, required=True, default=ConstValue(value=1)),
        FieldDecl(name="tags", type=VarType.ARRAY_STRING, description="标签"),
    ),
    outputs=(),
)
CHAT_IO = AgentIo(
    agent_id=CHAT_AGENT,
    version_id=CHAT_VERSION,
    name="人事助手",
    description="",
    kind=AgentKind.CHAT,
    inputs=(),
    outputs=(),
)
BASE: dict[str, Any] = {
    "model": {"model_or_route": "route_main"},
    "system_prompt": "你是助理",
    "query": "{{#sys.query#}}",
    "agent_tools": [
        {"agent_id": TASK_AGENT, "name": "write_report", "description": ""},
        {"agent_id": CHAT_AGENT, "name": "ask_hr", "description": "问人事制度"},
    ],
}


@pytest.fixture(autouse=True, params=[AGENT_HARNESS, SKILL_HARNESS])
def harness(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """没绑技能时两个版本一样：每个用例对两个版本各跑一遍。"""
    version: str = request.param
    monkeypatch.setitem(BASE, "harness", version)
    return version


def _call(call_id: str, name: str, arguments: dict[str, Any] | str) -> ToolCallPart:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    return ToolCallPart(id=call_id, name=name, arguments_json=raw)


def _turn(*calls: ToolCallPart) -> ChatResponse:
    return routed_response("", tool_calls=calls, finish_reason="tool_calls", tokens_in=10)


def _hub(*responses: ChatResponse) -> FakeModelHub:
    queue = [*responses, routed_response("好了", tokens_in=30, tokens_out=5)]
    return FakeModelHub(chat_handler=lambda _request: queue.pop(0))


def _child(**overrides: Any) -> AgentCallResult:
    values: dict[str, Any] = {
        "run_id": CHILD,
        "status": "succeeded",
        "kind": AgentKind.TASK,
        "outputs": {"report": "本周完成了三件事"},
        "usage": CHILD_USAGE,
    }
    values.update(overrides)
    return AgentCallResult(**values)


def _ctx(hub: FakeModelHub, *results: AgentCallResult | Exception, **extra: Any) -> FakeNodeContext:
    queue = list(results)

    async def agents(call: AgentCall) -> AgentCallResult:
        result = queue.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    meta = run_meta(
        subflows={f"agent/{TASK_AGENT}": TASK_VERSION, f"agent/{CHAT_AGENT}": CHAT_VERSION},
        targets={TASK_VERSION: TASK_IO, CHAT_VERSION: CHAT_IO},
    )
    ctx = FakeNodeContext(meta=meta, model_hub=hub, agents=agents, node_id="agent", **extra)
    return ctx.set("sys", "query", "写周报")


async def _run(ctx: FakeNodeContext, **config: Any) -> NodeOutcome:
    planned = node(NodeType.AGENT, {**BASE, **config}, node_id="agent")
    return await AgentExecutor().run(planned, ctx)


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


def _records(outcome: NodeOutcome) -> list[dict[str, Any]]:
    assert outcome.detail is not None
    return list(outcome.detail["tool_calls"])


# ---------------------------------------------------------------- 函数列表


async def test_functions_follow_the_targets() -> None:
    hub = _hub()
    await _run(_ctx(hub))
    (request,) = hub.chat_calls
    specs = {spec.name: spec for spec in request.tools}
    assert list(specs) == ["write_report", "ask_hr"]
    # 说明为空时用目标的说明；配置了就用配置的
    assert specs["write_report"].description == "按主题写一份周报"
    assert specs["ask_hr"].description == "问人事制度"
    assert specs["ask_hr"].input_schema == {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
        "additionalProperties": False,
    }


def test_task_parameters_follow_the_start_inputs() -> None:
    assert parameters_schema(TASK_IO) == {
        "type": "object",
        "properties": {
            "topic": {"type": "string", "description": "主题"},
            "tone": {"type": "string", "enum": ["正式", "轻松"], "maxLength": 4},
            "pages": {"type": "number"},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "标签"},
        },
        # 必填但有默认值的可以不给
        "required": ["topic"],
        "additionalProperties": False,
    }


async def test_the_description_falls_back_to_the_target_name() -> None:
    hub = _hub()
    tools = [{"agent_id": CHAT_AGENT, "name": "ask_hr", "description": ""}]
    await _run(_ctx(hub), agent_tools=tools)
    (spec,) = hub.chat_calls[0].tools
    assert spec.description == "人事助手"


async def test_a_target_missing_from_the_snapshot_fails_the_node() -> None:
    hub = _hub()
    tools = [{"agent_id": "agt_gone", "name": "gone", "description": ""}]
    outcome = await _run(_ctx(hub), agent_tools=tools)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code == RunErrorCode.SUBFLOW_FAILED
    assert hub.chat_calls == []


def test_agent_functions_never_shadow_operations() -> None:
    function = AgentFunction(
        name="write_report",
        description="",
        parameters={"type": "object"},
        call_site=f"agent/{TASK_AGENT}",
        agent_id=TASK_AGENT,
        kind=AgentKind.TASK,
    )
    table = NO_FUNCTIONS.with_agents({"write_report": function})
    assert [spec.name for spec in table.specs] == ["write_report"]


# ---------------------------------------------------------------- 调用


async def test_a_task_tool_runs_a_child_and_returns_its_outputs() -> None:
    arguments = {"topic": "周报", "tone": None, "tags": ["研发"]}
    hub = _hub(_turn(_call("c1", "write_report", arguments)))
    ctx = _ctx(hub, _child())
    outcome = await _run(ctx)

    (call,) = ctx.agent_calls
    # 调用点是「节点 id/目标智能体 id」；值为 null 的参数当作没给
    assert call == AgentCall(f"agent/{TASK_AGENT}", {"topic": "周报", "tags": ["研发"]})
    (result,) = _results(hub.chat_calls[1])
    content = json.dumps({"report": "本周完成了三件事"}, ensure_ascii=False, separators=(",", ":"))
    assert result.content == tool_result_block("write_report", content)
    assert not result.is_error

    announced, reported = (data for _name, data in ctx.events)
    assert announced == ToolCallData(
        node_id="agent",
        call_id="c1",
        agent_id=TASK_AGENT,
        arguments_preview={"topic": "周报", "tone": None, "tags": ["研发"]},
    )
    assert isinstance(reported, ToolResultData)
    assert (reported.status, reported.child_run_id) == ("succeeded", CHILD)
    assert [name for name, _data in ctx.events] == [
        RunEventName.TOOL_CALL,
        RunEventName.TOOL_RESULT,
    ]

    (record,) = _records(outcome)
    assert record["binding_id"] is None and record["operation"] is None
    assert (record["agent_id"], record["child_run_id"]) == (TASK_AGENT, CHILD)
    assert (record["function_name"], record["status"], record["error"]) == (
        "write_report",
        "succeeded",
        None,
    )


async def test_the_child_usage_counts_for_the_step_and_the_run() -> None:
    hub = _hub(_turn(_call("c1", "write_report", {"topic": "周报"})))
    ctx = _ctx(hub, _child())
    outcome = await _run(ctx)
    assert CHILD_USAGE in ctx.charged
    assert outcome.usage is not None
    # 两次调模型（10 + 30 入、0 + 5 出）加上子运行的
    assert (outcome.usage.input_tokens, outcome.usage.output_tokens) == (240, 45)
    assert outcome.usage.cost_cny == pytest.approx(0.05)


async def test_a_chat_tool_returns_the_answer_text() -> None:
    hub = _hub(_turn(_call("c1", "ask_hr", {"query": "年假几天"})))
    ctx = _ctx(hub, _child(kind=AgentKind.CHAT, outputs={"text": "年假 5 天"}))
    await _run(ctx)
    assert ctx.agent_calls[0].inputs == {"query": "年假几天"}
    (result,) = _results(hub.chat_calls[1])
    assert result.content == tool_result_block("ask_hr", "年假 5 天")


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        ("{oops", "参数不是 JSON 对象"),
        (r'{"topic": "周报\u0000"}', r"参数 topic 里有 NUL 字符（\u0000），不能调用"),
        (r'{"topic": "\ud83d"}', r"参数 topic 里有孤立的代理字符（\ud83d），不能调用"),
        ({"tone": "正式"}, "topic"),
        ({"topic": "周报", "unknown": 1}, "unknown"),
        ({"topic": "周报", "tone": "随便"}, "tone"),
    ],
)
async def test_invalid_arguments_go_back_without_a_child(
    arguments: dict[str, Any] | str, problem: str
) -> None:
    hub = _hub(_turn(_call("c1", "write_report", arguments)))
    ctx = _ctx(hub)
    outcome = await _run(ctx)
    assert ctx.agent_calls == []
    (result,) = _results(hub.chat_calls[1])
    assert result.is_error
    assert "调用失败（TOOL_ARGUMENTS_INVALID）" in result.content
    assert problem in result.content
    (record,) = _records(outcome)
    assert (record["status"], record["child_run_id"]) == ("failed", None)
    assert record["error"]["code"] == "TOOL_ARGUMENTS_INVALID"
    assert outcome.status == "succeeded"


@pytest.mark.parametrize("status", ["succeeded", "failed"])
async def test_child_text_that_cannot_be_stored_is_replaced(
    status: Literal["succeeded", "failed"],
) -> None:
    text = "年假\x00\ud83d"
    error = NodeError(RunErrorCode.TOOL_FAILED, text) if status == "failed" else None
    hub = _hub(_turn(_call("c1", "ask_hr", {"query": "年假"})))
    child = _child(status=status, kind=AgentKind.CHAT, outputs={"text": text}, error=error)
    ctx = _ctx(hub, child)
    outcome = await _run(ctx)
    (result,) = _results(hub.chat_calls[1])
    assert "年假\ufffd\ufffd" in result.content
    assert round_trip(outcome.detail)
    assert round_trip({"content": result.content})


async def test_a_failed_child_goes_back_with_its_code() -> None:
    error = NodeError(RunErrorCode.MODEL_UNAVAILABLE, "模型现在不可用")
    hub = _hub(_turn(_call("c1", "write_report", {"topic": "周报"})))
    ctx = _ctx(hub, _child(status="failed", outputs={}, error=error))
    outcome = await _run(ctx)
    (result,) = _results(hub.chat_calls[1])
    assert result.is_error
    assert result.content == tool_result_block(
        "write_report", "调用失败（MODEL_UNAVAILABLE）：模型现在不可用"
    )
    (record,) = _records(outcome)
    assert record["error"] == {"code": "MODEL_UNAVAILABLE", "message": "模型现在不可用"}
    assert record["child_run_id"] == CHILD
    assert outcome.status == "succeeded"
    assert CHILD_USAGE in ctx.charged


async def test_a_cancelled_child_goes_back_as_a_failure() -> None:
    hub = _hub(_turn(_call("c1", "write_report", {"topic": "周报"})))
    ctx = _ctx(hub, _child(status="cancelled", outputs={}))
    await _run(ctx)
    (result,) = _results(hub.chat_calls[1])
    assert "调用失败（SUBFLOW_FAILED）：子运行已取消" in result.content


async def test_a_call_refused_before_the_child_goes_back() -> None:
    refused = NodeExecutionError(RunErrorCode.SUBFLOW_FAILED, "子流程的调用链超过 2 层")
    hub = _hub(_turn(_call("c1", "write_report", {"topic": "周报"})))
    ctx = _ctx(hub, refused)
    outcome = await _run(ctx)
    (result,) = _results(hub.chat_calls[1])
    assert "调用失败（SUBFLOW_FAILED）：子流程的调用链超过 2 层" in result.content
    (record,) = _records(outcome)
    assert record["child_run_id"] is None
    assert outcome.status == "succeeded"


async def test_the_run_token_limit_fails_the_node_after_recording_the_call() -> None:
    hub = _hub(_turn(_call("c1", "write_report", {"topic": "周报"})))
    ctx = _ctx(hub, _child(), max_run_tokens=100)
    outcome = await _run(ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code == RunErrorCode.TOKEN_LIMIT_EXCEEDED
    (record,) = _records(outcome)
    assert record["child_run_id"] == CHILD
    assert outcome.usage is not None
    assert outcome.usage.input_tokens == 210
    # 交回结果之前就停了：模型只调了一次
    assert len(hub.chat_calls) == 1


async def test_duplicate_call_ids_get_a_suffix() -> None:
    calls = (
        _call("", "write_report", {"topic": "一"}),
        _call("", "ask_hr", {"query": "二"}),
    )
    hub = _hub(_turn(*calls))
    ctx = _ctx(hub, _child(), _child(kind=AgentKind.CHAT, outputs={"text": "好"}))
    outcome = await _run(ctx)
    assert [record["call_id"] for record in _records(outcome)] == ["call", "call#2"]
    results = _results(hub.chat_calls[1])
    # 交回模型的结果仍对上模型给的 id
    assert [part.tool_call_id for part in results] == ["", ""]
