"""调模型：组装请求、计量归属、流式转发、累计用量、错误码（docs/design/agent-v1.md 第 15、16 节）。

智能体、大模型、问题分类、参数提取四种节点共用。网关的错误分两类（第 9.2 节）：
- 候选都不可用、限流、凭据失效、停用、驻留不满足：MODEL_UNAVAILABLE，可重试；
- 模型返回了错误（参数被拒、上下文超长）、内容被拦截：MODEL_ERROR。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from app.agent.dsl import DslModel, ModelSelection
from app.core.errors import AppError
from app.model_hub.domain import (
    AttributionContext,
    CanonicalMessage,
    ChatRequest,
    ChatResponse,
    DataResidency,
    ModelCredentialError,
    ModelRateLimitedError,
    ModelUpstreamUnavailableError,
    ReasoningConfig,
    ReasoningEffort,
    ResponseFormatConfig,
    SovereigntyViolationError,
    ToolSpec,
    UsagePurpose,
)
from app.model_hub.domain.exceptions import UpstreamModelNotFoundError
from app.runtime.engine.context import (
    NodeContext,
    NodeExecutionError,
    PlannedNode,
    RunMeta,
    StepUsage,
)
from app.runtime.enums import RunErrorCode

__all__ = [
    "RUN_RESIDENCY",
    "CallLog",
    "ModelReply",
    "call_model",
    "chat_request",
    "model_error_code",
    "node_config",
    "run_attribution",
    "step_usage",
]

# 驻留上限不收紧：发往哪里由所选的模型和路由决定（同 knowledge-v1.md 第 0 节），路由自己的上限
# 照常生效。用 AttributionContext 的默认值 domestic，搭建者选的境外模型在运行时会一律被拒，
# 而发布时并不查驻留
RUN_RESIDENCY = DataResidency.OVERSEAS

_UNAVAILABLE_ERRORS = (
    ModelRateLimitedError,
    ModelUpstreamUnavailableError,
    ModelCredentialError,
    SovereigntyViolationError,
    UpstreamModelNotFoundError,
)
# 规划阶段就不可用：这几个是普通 AppError，不是 ModelGatewayError
_UNAVAILABLE_CODES = frozenset(
    {"MODEL_NOT_FOUND_OR_DISABLED", "MODEL_ROUTE_DISABLED", "MODEL_CAPABILITY_UNSUPPORTED"}
)


def node_config[C: DslModel](node: PlannedNode, config_type: type[C]) -> C:
    """取节点配置并收窄类型；类型对不上说明注册表登记错了执行器。"""
    config = node.node.config
    if not isinstance(config, config_type):
        raise TypeError(f"节点 {node.id} 的配置不是 {config_type.__name__}")
    return config


def run_attribution(meta: RunMeta, *, purpose: UsagePurpose | None = None) -> AttributionContext:
    """计量归属（第 15.5 节）：purpose 不传时按运行区分，检索传 retrieval。"""
    return AttributionContext(
        agent_id=meta.agent_id,
        agent_version_id=meta.agent_version_id,
        user_id=meta.principal.user_id,
        department_id=meta.department_id,
        conversation_id=meta.conversation_id,
        run_id=meta.run_id,
        max_data_residency=RUN_RESIDENCY,
        purpose=purpose or meta.purpose,
    )


def model_error_code(exc: AppError) -> RunErrorCode:
    if isinstance(exc, _UNAVAILABLE_ERRORS) or exc.code in _UNAVAILABLE_CODES:
        return RunErrorCode.MODEL_UNAVAILABLE
    return RunErrorCode.MODEL_ERROR


def chat_request(
    ctx: NodeContext,
    selection: ModelSelection,
    messages: Sequence[CanonicalMessage],
    *,
    fallback_models: Sequence[str] = (),
    max_output_tokens: int | None = None,
    response_format: ResponseFormatConfig | None = None,
    tools: Sequence[ToolSpec] = (),
) -> ChatRequest:
    """按模型选择组装请求；没选模型时节点失败（发布校验会拦住，这里兜底）。"""
    target = selection.model_or_route
    if not target:
        raise NodeExecutionError(RunErrorCode.MODEL_UNAVAILABLE, "节点没有选模型")
    params = selection.params
    effort = params.reasoning_effort
    return ChatRequest(
        model_or_route=target,
        messages=tuple(messages),
        tools=tuple(tools),
        fallback_models=tuple(fallback_models),
        temperature=params.temperature,
        top_p=params.top_p,
        max_output_tokens=max_output_tokens,
        reasoning=ReasoningConfig(effort=ReasoningEffort(effort)) if effort else None,
        response_format=response_format or ResponseFormatConfig(),
        attribution=run_attribution(ctx.meta),
    )


def step_usage(response: ChatResponse) -> StepUsage:
    """思考的 token 记进输出：适配器把它从 completion 里拆了出来，计量也是合起来算的。"""
    usage = response.usage
    return StepUsage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens + usage.reasoning_tokens,
        cost_cny=response.cost_cny,
        models=(response.route_trace.resolved_model_id,),
    )


@dataclass
class CallLog:
    """一个节点里每次调模型的记录：合计用量和每一步的详情。节点失败时也带上已经发生的部分。"""

    steps: list[dict[str, Any]] = field(default_factory=list)
    total: StepUsage | None = None

    def record(self, request: ChatRequest, response: ChatResponse) -> StepUsage:
        usage = step_usage(response)
        trace = response.route_trace
        self.steps.append(
            {
                "requested": request.model_or_route,
                "model": trace.resolved_model_id,
                "model_name": trace.resolved_model_name,
                "provider_id": trace.provider_id,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cost_cny": usage.cost_cny,
                "finish_reason": response.finish_reason,
                # 凭据和端点地址不进步骤：调试面板谁都能看，模型中心的流水里有
                "route_trace": {
                    "transition": trace.transition,
                    "reason": trace.reason,
                    "attempts": trace.attempts,
                },
            }
        )
        self.total = usage if self.total is None else _added(self.total, usage)
        return usage

    def record_failure(self, request: ChatRequest, exc: AppError) -> None:
        self.steps.append({"requested": request.model_or_route, "error": exc.code})

    def absorb(self, usage: StepUsage) -> None:
        """不是调模型的用量（智能体工具的子运行）：只并进合计，不记一步。"""
        self.total = usage if self.total is None else _added(self.total, usage)

    def annotate(self, **values: Any) -> None:
        """给最近一步补充信息，如智能体节点这一步要调的工具。"""
        if self.steps:
            self.steps[-1].update(values)


def _added(left: StepUsage, right: StepUsage) -> StepUsage:
    models = (*left.models, *(model for model in right.models if model not in left.models))
    return replace(
        left,
        input_tokens=left.input_tokens + right.input_tokens,
        output_tokens=left.output_tokens + right.output_tokens,
        cost_cny=left.cost_cny + right.cost_cny,
        models=models,
    )


@dataclass(frozen=True, slots=True)
class ModelReply:
    """text 是这次调用的文本：流式时就是转发出去的增量拼起来的。"""

    text: str
    response: ChatResponse


async def _streamed(ctx: NodeContext, request: ChatRequest) -> ModelReply:
    """每收到一段先查取消，再把文本写进分接口；思考过程不转发。"""
    stream = ctx.model_hub.chat_stream(request)
    pieces: list[str] = []
    final: ChatResponse | None = None
    try:
        async for event in stream:
            ctx.check_cancelled()
            if event.kind == "text.delta" and event.text_delta:
                ctx.stream_text(event.text_delta)
                pieces.append(event.text_delta)
            elif event.kind == "stream.end":
                final = event.response
    finally:
        # 取消或出错时及时关掉上游的流，归还自建模型的并发槽位
        if isinstance(stream, AsyncGenerator):
            await stream.aclose()
    if final is None:
        raise NodeExecutionError(RunErrorCode.MODEL_ERROR, "模型的流式输出没有正常结束")
    text = "".join(pieces)
    if not text and final.text:
        # 上游没给增量、只在结尾给了全文：补发一次，回复节点和输出保持一致
        ctx.stream_text(final.text)
        text = final.text
    return ModelReply(text=text, response=final)


async def call_model(
    ctx: NodeContext, request: ChatRequest, log: CallLog, *, stream: bool
) -> ModelReply:
    """调一次模型：记用量和详情，计入整次运行的 token；失败抛 NodeExecutionError。"""
    ctx.check_cancelled()
    try:
        if stream:
            reply = await _streamed(ctx, request)
        else:
            response = await ctx.model_hub.chat(request)
            reply = ModelReply(text=response.text, response=response)
    except AppError as exc:
        log.record_failure(request, exc)
        raise NodeExecutionError(model_error_code(exc), exc.detail or exc.title) from exc
    ctx.charge_tokens(log.record(request, reply.response))
    if reply.response.finish_reason == "content_filter":
        raise NodeExecutionError(RunErrorCode.MODEL_ERROR, "模型的输出被内容安全策略拦截")
    return reply
