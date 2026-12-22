"""调模型的公共部分：请求、计量归属、流式转发、用量和错误码（agent-v1.md 第 9.2、15.5 节）。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest

from app.agent.dsl import ModelSelection
from app.core.errors import AppError
from app.model_hub.domain import (
    CanonicalMessage,
    ChatRequest,
    ChatResponse,
    ChatStreamEvent,
    ContentFilteredError,
    ContextLengthExceededError,
    DataResidency,
    ModelCredentialError,
    ModelGatewayError,
    ModelRateLimitedError,
    ModelUpstreamUnavailableError,
    ReasoningEffort,
    SovereigntyViolationError,
    UsagePurpose,
)
from app.model_hub.domain.exceptions import UpstreamModelNotFoundError
from app.runtime.engine.context import NodeExecutionError, RunCancelledError, StepUsage
from app.runtime.enums import RunErrorCode
from app.runtime.harness.calls import (
    CallLog,
    call_model,
    chat_request,
    model_error_code,
    run_attribution,
)
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.runtime_fakes import FakeNodeContext, run_meta
from tests.helpers.runtime_harness_fakes import routed_response

pytestmark = pytest.mark.unit

MESSAGES = (CanonicalMessage.user("你好"),)


def _selection(**params: object) -> ModelSelection:
    return ModelSelection.model_validate({"model_or_route": "route_main", "params": params})


def _request(ctx: FakeNodeContext) -> ChatRequest:
    return chat_request(ctx, _selection(), MESSAGES)


def _hub(*responses: ChatResponse) -> FakeModelHub:
    queue = list(responses)
    return FakeModelHub(chat_handler=lambda _request: queue.pop(0))


def test_attribution_comes_from_the_run_meta() -> None:
    meta = run_meta(purpose=UsagePurpose.AGENT_DEBUG, agent_version_id=None)
    attribution = run_attribution(meta)
    assert attribution.agent_id == "agent_test"
    assert attribution.agent_version_id is None
    assert attribution.user_id == "usr_tester"
    assert attribution.department_id == "grp_dev"
    assert attribution.conversation_id == "conv_test"
    assert attribution.run_id == "run_test"
    assert attribution.purpose is UsagePurpose.AGENT_DEBUG
    assert attribution.max_data_residency is DataResidency.OVERSEAS
    assert run_attribution(meta, purpose=UsagePurpose.RETRIEVAL).purpose is UsagePurpose.RETRIEVAL


def test_request_carries_the_model_choice_and_params() -> None:
    ctx = FakeNodeContext()
    selection = _selection(temperature=0.3, top_p=0.8, reasoning_effort="high")
    request = chat_request(
        ctx, selection, MESSAGES, fallback_models=["mdl_backup"], max_output_tokens=500
    )
    assert request.model_or_route == "route_main"
    assert request.fallback_models == ("mdl_backup",)
    assert (request.temperature, request.top_p, request.max_output_tokens) == (0.3, 0.8, 500)
    assert request.reasoning is not None
    assert request.reasoning.effort is ReasoningEffort.HIGH
    assert request.response_format.kind == "text"
    assert request.tools == ()
    assert request.attribution == run_attribution(ctx.meta)


def test_request_leaves_unset_params_to_the_model() -> None:
    request = _request(FakeNodeContext())
    assert (request.temperature, request.top_p, request.reasoning) == (None, None, None)


def test_request_without_a_model_fails_as_unavailable() -> None:
    with pytest.raises(NodeExecutionError) as caught:
        chat_request(FakeNodeContext(), ModelSelection(), MESSAGES)
    assert caught.value.code is RunErrorCode.MODEL_UNAVAILABLE


async def test_non_streaming_call_records_usage_and_charges_the_run() -> None:
    hub = _hub(
        routed_response("你好", tokens_in=10, tokens_out=4, reasoning_tokens=3, cost_cny=0.2)
    )
    ctx = FakeNodeContext(model_hub=hub)
    log = CallLog()
    reply = await call_model(ctx, _request(ctx), log, stream=False)
    assert reply.text == "你好"
    assert hub.stream_calls == []
    assert ctx.streamed == []
    expected = StepUsage(input_tokens=10, output_tokens=7, cost_cny=0.2, models=("mdl_main",))
    assert log.total == expected
    assert ctx.charged == [expected]


async def test_step_detail_keeps_the_route_decision_but_not_credentials() -> None:
    response = routed_response(
        "好", model_id="mdl_backup", requested="route_main", transition="degraded", reason="限流"
    )
    ctx = FakeNodeContext(model_hub=_hub(response))
    log = CallLog()
    await call_model(ctx, _request(ctx), log, stream=False)
    (step,) = log.steps
    assert step["requested"] == "route_main"
    assert step["model"] == "mdl_backup"
    assert step["route_trace"] == {"transition": "degraded", "reason": "限流", "attempts": 2}
    flat = repr(step)
    assert "cred_secret" not in flat
    assert "internal.example" not in flat


async def test_usage_adds_up_across_calls_and_lists_each_model_once() -> None:
    hub = _hub(
        routed_response("一", model_id="mdl_a", tokens_in=1, tokens_out=2, cost_cny=0.1),
        routed_response("二", model_id="mdl_b", tokens_in=3, tokens_out=4, cost_cny=0.2),
        routed_response("三", model_id="mdl_a", tokens_in=5, tokens_out=6),
    )
    ctx = FakeNodeContext(model_hub=hub)
    log = CallLog()
    for _ in range(3):
        await call_model(ctx, _request(ctx), log, stream=False)
    assert log.total is not None
    assert (log.total.input_tokens, log.total.output_tokens) == (9, 12)
    assert log.total.cost_cny == pytest.approx(0.3)
    assert log.total.models == ("mdl_a", "mdl_b")
    assert len(log.steps) == len(ctx.charged) == 3


async def test_streaming_forwards_each_text_delta_in_order() -> None:
    hub = _hub(routed_response("第一段第二段", thinking="想一想", tokens_out=6))
    hub.stream_chunk_chars = 3
    ctx = FakeNodeContext(model_hub=hub, streaming=True)
    reply = await call_model(ctx, _request(ctx), CallLog(), stream=True)
    assert hub.stream_calls == hub.chat_calls
    assert ctx.streamed == ["第一段", "第二段"]
    assert reply.text == "第一段第二段"
    assert reply.response.reasoning_text == "想一想"


async def test_streaming_stops_when_the_run_is_cancelled() -> None:
    closed: list[bool] = []

    @dataclass
    class CancellingHub:
        ctx: FakeNodeContext | None = None
        calls: list[ChatRequest] = field(default_factory=list)

        async def chat(self, request: ChatRequest) -> ChatResponse:
            raise AssertionError("应该走流式")

        async def chat_stream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
            assert self.ctx is not None
            try:
                yield ChatStreamEvent(kind="text.delta", text_delta="一")
                self.ctx.cancelled = True
                yield ChatStreamEvent(kind="text.delta", text_delta="二")
                yield ChatStreamEvent(kind="text.delta", text_delta="三")
            finally:
                closed.append(True)

    hub = CancellingHub()
    ctx = FakeNodeContext(model_hub=hub, streaming=True)
    hub.ctx = ctx
    with pytest.raises(RunCancelledError):
        await call_model(ctx, _request(ctx), CallLog(), stream=True)
    assert ctx.streamed == ["一"]
    assert closed == [True]
    assert ctx.charged == []


async def test_cancelled_run_does_not_call_the_model() -> None:
    hub = _hub(routed_response("不会用到"))
    ctx = FakeNodeContext(model_hub=hub, cancelled=True)
    with pytest.raises(RunCancelledError):
        await call_model(ctx, _request(ctx), CallLog(), stream=False)
    assert hub.chat_calls == []


async def test_stream_broken_midway_maps_the_gateway_error() -> None:
    hub = _hub(routed_response("一二三四五六七八"))
    hub.stream_failure = (1, ModelUpstreamUnavailableError("上游断开"))
    ctx = FakeNodeContext(model_hub=hub, streaming=True)
    log = CallLog()
    with pytest.raises(NodeExecutionError) as caught:
        await call_model(ctx, _request(ctx), log, stream=True)
    assert caught.value.code is RunErrorCode.MODEL_UNAVAILABLE
    assert caught.value.message == "上游断开"
    assert ctx.streamed == ["一二三四"]
    assert log.steps == [{"requested": "route_main", "error": "MODEL_UPSTREAM_UNAVAILABLE"}]
    assert log.total is None


async def test_stream_without_an_end_event_is_a_model_error() -> None:
    class EndlessHub:
        async def chat(self, request: ChatRequest) -> ChatResponse:
            raise AssertionError("应该走流式")

        async def chat_stream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
            yield ChatStreamEvent(kind="text.delta", text_delta="半句")

    ctx = FakeNodeContext(model_hub=EndlessHub(), streaming=True)
    with pytest.raises(NodeExecutionError) as caught:
        await call_model(ctx, _request(ctx), CallLog(), stream=True)
    assert caught.value.code is RunErrorCode.MODEL_ERROR


async def test_stream_with_only_a_final_text_forwards_it_once() -> None:
    final = routed_response("整段回答")

    class FinalOnlyHub:
        async def chat(self, request: ChatRequest) -> ChatResponse:
            raise AssertionError("应该走流式")

        async def chat_stream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
            yield ChatStreamEvent(kind="stream.end", response=final)

    ctx = FakeNodeContext(model_hub=FinalOnlyHub(), streaming=True)
    reply = await call_model(ctx, _request(ctx), CallLog(), stream=True)
    assert ctx.streamed == ["整段回答"]
    assert reply.text == "整段回答"


async def test_content_filtered_output_fails_after_charging() -> None:
    hub = _hub(routed_response("", finish_reason="content_filter", tokens_in=5))
    ctx = FakeNodeContext(model_hub=hub)
    log = CallLog()
    with pytest.raises(NodeExecutionError) as caught:
        await call_model(ctx, _request(ctx), log, stream=False)
    assert caught.value.code is RunErrorCode.MODEL_ERROR
    assert len(ctx.charged) == 1
    assert log.total is not None


async def test_run_token_limit_fails_the_call_with_usage_recorded() -> None:
    hub = _hub(routed_response("好", tokens_in=80, tokens_out=30))
    ctx = FakeNodeContext(model_hub=hub, max_run_tokens=100)
    log = CallLog()
    with pytest.raises(NodeExecutionError) as caught:
        await call_model(ctx, _request(ctx), log, stream=False)
    assert caught.value.code is RunErrorCode.TOKEN_LIMIT_EXCEEDED
    assert log.total is not None
    assert log.total.input_tokens == 80


def _planner_error(code: str) -> AppError:
    return AppError(status_code=409, code=code, title="模型不可用")


@pytest.mark.parametrize(
    "error",
    [
        ModelRateLimitedError("限流"),
        ModelUpstreamUnavailableError("所有候选都失败了"),
        ModelCredentialError("凭据失效"),
        SovereigntyViolationError("驻留不满足"),
        UpstreamModelNotFoundError("上游没有这个模型"),
        _planner_error("MODEL_NOT_FOUND_OR_DISABLED"),
        _planner_error("MODEL_ROUTE_DISABLED"),
        _planner_error("MODEL_CAPABILITY_UNSUPPORTED"),
    ],
)
async def test_unavailable_models_map_to_model_unavailable(error: AppError) -> None:
    assert model_error_code(error) is RunErrorCode.MODEL_UNAVAILABLE

    def fail(_request: ChatRequest) -> ChatResponse:
        raise error

    ctx = FakeNodeContext(model_hub=FakeModelHub(chat_handler=fail))
    with pytest.raises(NodeExecutionError) as caught:
        await call_model(ctx, _request(ctx), CallLog(), stream=False)
    assert caught.value.code is RunErrorCode.MODEL_UNAVAILABLE
    assert caught.value.message == (error.detail or error.title)


@pytest.mark.parametrize(
    "error",
    [
        ContextLengthExceededError("超出上下文"),
        ContentFilteredError("被拦截"),
        ModelGatewayError(status_code=400, code="MODEL_BAD_REQUEST", title="参数被拒"),
        AppError(status_code=400, code="MODEL_PARAMS_INVALID", title="参数不合法"),
    ],
)
async def test_errors_returned_by_the_model_map_to_model_error(error: AppError) -> None:
    def fail(_request: ChatRequest) -> ChatResponse:
        raise error

    ctx = FakeNodeContext(model_hub=FakeModelHub(chat_handler=fail))
    log = CallLog()
    with pytest.raises(NodeExecutionError) as caught:
        await call_model(ctx, _request(ctx), log, stream=False)
    assert caught.value.code is RunErrorCode.MODEL_ERROR
    assert log.steps == [{"requested": "route_main", "error": error.code}]
