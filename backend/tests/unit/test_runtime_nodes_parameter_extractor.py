"""参数提取节点：可为 null 的结构化输出、missing、本地校验（agent-v1.md 第 3.2、16 节）。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import NodeType
from app.model_hub.domain import ChatRequest, ChatResponse, ModelCredentialError
from app.runtime.engine.context import NodeOutcome
from app.runtime.enums import RunErrorCode
from app.runtime.nodes.parameter_extractor import ParameterExtractorExecutor
from tests.helpers.knowledge_fakes import FakeModelHub, json_response, structured_handler
from tests.helpers.runtime_fakes import FakeNodeContext
from tests.helpers.runtime_harness_fakes import node, routed_response

pytestmark = pytest.mark.unit

PARAMETERS = [
    {"name": "city", "type": "string", "required": True, "description": "出发城市"},
    {"name": "days", "type": "number", "required": True, "label": "天数"},
    {"name": "level", "type": "string", "options": ["经济", "商务"]},
    {"name": "people", "type": "array[string]"},
]
BASE: dict[str, Any] = {
    "model": {"model_or_route": "route_small"},
    "query": "{{#sys.query#}}",
    "parameters": PARAMETERS,
    "instruction": "日期按北京时间",
}


def _ctx(handler: Any, **extra: Any) -> tuple[FakeNodeContext, FakeModelHub]:
    hub = FakeModelHub(chat_handler=handler)
    ctx = FakeNodeContext(model_hub=hub, **extra).set("sys", "query", "下周去上海出差三天")
    return ctx, hub


async def _run(ctx: FakeNodeContext, **config: Any) -> NodeOutcome:
    planned_node = node(NodeType.PARAMETER_EXTRACTOR, {**BASE, **config}, node_id="extract")
    return await ParameterExtractorExecutor().run(planned_node, ctx)


async def test_extracted_parameters_and_missing_ones() -> None:
    ctx, _hub = _ctx(structured_handler({"city": "上海", "level": "商务"}))
    outcome = await _run(ctx)
    assert outcome.status == "succeeded"
    assert outcome.outputs == {
        "city": "上海",
        "days": None,
        "level": "商务",
        "people": None,
        "missing": ["days"],
    }
    assert outcome.detail is not None
    assert outcome.detail["steps"][0]["missing"] == ["days"]


async def test_outputs_match_the_declared_outputs() -> None:
    planned_node = node(NodeType.PARAMETER_EXTRACTOR, BASE)
    ctx, _hub = _ctx(structured_handler({"city": "上海", "days": 3}))
    outcome = await ParameterExtractorExecutor().run(planned_node, ctx)
    assert set(outcome.outputs) == {output.name for output in planned_node.outputs}
    assert outcome.outputs["missing"] == []


async def test_schema_lets_every_parameter_be_null() -> None:
    ctx, hub = _ctx(structured_handler({}), streaming=True)
    await _run(ctx)
    (request,) = hub.chat_calls
    assert hub.stream_calls == []
    response_format = request.response_format
    assert response_format.kind == "json_schema"
    assert response_format.schema_name == "parameters"
    schema = response_format.json_schema
    assert schema is not None
    assert schema["required"] == ["city", "days", "level", "people"]
    assert schema["properties"]["city"] == {"type": ["string", "null"], "description": "出发城市"}
    assert schema["properties"]["level"]["enum"] == ["经济", "商务", None]
    system, user = request.messages
    assert "- city（string，必填）：出发城市" in system.plain_text()
    assert "- days（number，必填）：天数" in system.plain_text()
    assert "- people（array[string]）" in system.plain_text()
    assert system.plain_text().endswith("补充说明：\n日期按北京时间")
    assert user.plain_text() == "下周去上海出差三天"


async def test_nothing_found_is_not_a_failure() -> None:
    ctx, _hub = _ctx(lambda _request: json_response({}))
    outcome = await _run(ctx)
    assert outcome.status == "succeeded"
    assert outcome.outputs["missing"] == ["city", "days"]


async def test_blank_strings_count_as_not_found() -> None:
    ctx, _hub = _ctx(lambda _request: json_response({"city": "  ", "days": 3}))
    outcome = await _run(ctx)
    assert outcome.outputs["city"] is None
    assert outcome.outputs["missing"] == ["city"]


@pytest.mark.parametrize(
    "text",
    ["上海，三天", '{"days": "三"}', '{"level": "头等"}', '{"people": "张三"}', "[]"],
)
async def test_output_that_breaks_the_declaration_is_invalid(text: str) -> None:
    ctx, _hub = _ctx(lambda _request: routed_response(text, tokens_in=4))
    outcome = await _run(ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.OUTPUT_INVALID
    assert outcome.usage is not None


async def test_credential_failure_is_unavailable() -> None:
    def fail(_request: ChatRequest) -> ChatResponse:
        raise ModelCredentialError("凭据失效")

    ctx, _hub = _ctx(fail)
    outcome = await _run(ctx)
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.MODEL_UNAVAILABLE
