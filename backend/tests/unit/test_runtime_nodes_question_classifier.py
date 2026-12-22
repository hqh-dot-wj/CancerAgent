"""问题分类节点：结构化输出、出口和失败（docs/design/agent-v1.md 第 3.2、16 节）。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import NodeType
from app.model_hub.domain import ChatRequest, ChatResponse, ModelRateLimitedError
from app.runtime.engine.context import HistoryTurn, NodeOutcome
from app.runtime.enums import RunErrorCode
from app.runtime.nodes.question_classifier import QuestionClassifierExecutor
from tests.helpers.knowledge_fakes import FakeModelHub, json_response
from tests.helpers.runtime_fakes import FakeNodeContext
from tests.helpers.runtime_harness_fakes import node, routed_response

pytestmark = pytest.mark.unit

CLASSES = [
    {"id": "refund", "name": "退款", "description": "要退钱、退货"},
    {"id": "invoice", "name": "发票"},
    {"id": "other"},
]
BASE: dict[str, Any] = {
    "model": {"model_or_route": "route_small"},
    "query": "{{#sys.query#}}",
    "classes": CLASSES,
    "instruction": "拿不准时选 other",
}


def _ctx(handler: Any, **extra: Any) -> tuple[FakeNodeContext, FakeModelHub]:
    hub = FakeModelHub(chat_handler=handler)
    ctx = FakeNodeContext(model_hub=hub, **extra).set("sys", "query", "我要退货")
    return ctx, hub


def _answer(value: Any) -> Any:
    return lambda _request: json_response(value, model="mdl_small", tokens_in=7)


async def _run(ctx: FakeNodeContext, **config: Any) -> NodeOutcome:
    planned_node = node(NodeType.QUESTION_CLASSIFIER, {**BASE, **config}, node_id="classify")
    return await QuestionClassifierExecutor().run(planned_node, ctx)


async def test_picked_class_becomes_the_outputs_and_the_handle() -> None:
    ctx, hub = _ctx(_answer({"class_id": "refund"}))
    outcome = await _run(ctx)
    assert outcome.status == "succeeded"
    assert outcome.outputs == {"class_id": "refund", "class_name": "退款"}
    assert outcome.handles == ("refund",)
    assert outcome.usage is not None
    assert outcome.usage.input_tokens == 7
    assert outcome.detail is not None
    assert outcome.detail["steps"][0]["class_id"] == "refund"


async def test_handles_are_the_class_ids() -> None:
    planned_node = node(NodeType.QUESTION_CLASSIFIER, BASE)
    assert planned_node.handles == ("refund", "invoice", "other")
    ctx, _hub = _ctx(_answer({"class_id": "other"}))
    outcome = await QuestionClassifierExecutor().run(planned_node, ctx)
    assert outcome.handles[0] in planned_node.handles
    assert set(outcome.outputs) == {output.name for output in planned_node.outputs}


async def test_request_limits_the_answer_to_the_class_ids() -> None:
    ctx, hub = _ctx(_answer({"class_id": "invoice"}), streaming=True)
    await _run(ctx)
    (request,) = hub.chat_calls
    assert hub.stream_calls == []
    assert ctx.streamed == []
    response_format = request.response_format
    assert response_format.kind == "json_schema"
    assert response_format.schema_name == "question_class"
    assert response_format.json_schema == {
        "type": "object",
        "properties": {"class_id": {"type": "string", "enum": ["refund", "invoice", "other"]}},
        "required": ["class_id"],
        "additionalProperties": False,
    }
    system, user = request.messages
    assert system.role == "system"
    assert "- refund：退款。要退钱、退货" in system.plain_text()
    assert "- invoice：发票" in system.plain_text()
    assert "- other\n" in system.plain_text()
    assert system.plain_text().endswith("补充说明：\n拿不准时选 other")
    assert (user.role, user.plain_text()) == ("user", "我要退货")


async def test_history_turns_go_between_system_and_query() -> None:
    turns = (HistoryTurn("买了个杯子", "好的"),)
    ctx, hub = _ctx(_answer({"class_id": "refund"}), turns=turns)
    await _run(ctx, history_turns=1)
    roles = [message.role for message in hub.chat_calls[0].messages]
    assert roles == ["system", "user", "assistant", "user"]


@pytest.mark.parametrize(
    "text", ["refund", " Refund\n", '"refund"', '```json\n{"class_id": "refund"}\n```']
)
async def test_plain_or_fenced_answers_are_understood(text: str) -> None:
    ctx, _hub = _ctx(lambda _request: routed_response(text))
    outcome = await _run(ctx)
    assert outcome.outputs["class_id"] == "refund"


async def test_class_outside_the_list_is_no_match() -> None:
    ctx, _hub = _ctx(_answer({"class_id": "complaint"}))
    outcome = await _run(ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.CLASSIFIER_NO_MATCH
    assert "complaint" in outcome.error.message
    assert outcome.usage is not None


@pytest.mark.parametrize("text", ["我觉得是退款", '{"label": "refund"}', '{"class_id": 1}'])
async def test_unreadable_answer_is_invalid_output(text: str) -> None:
    ctx, _hub = _ctx(lambda _request: routed_response(text))
    outcome = await _run(ctx)
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.OUTPUT_INVALID


async def test_no_classes_is_no_match_without_calling_the_model() -> None:
    ctx = FakeNodeContext().set("sys", "query", "我要退货")
    outcome = await _run(ctx, classes=[])
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.CLASSIFIER_NO_MATCH


async def test_rate_limited_model_is_unavailable() -> None:
    def fail(_request: ChatRequest) -> ChatResponse:
        raise ModelRateLimitedError("限流")

    ctx, _hub = _ctx(fail)
    outcome = await _run(ctx)
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.MODEL_UNAVAILABLE
