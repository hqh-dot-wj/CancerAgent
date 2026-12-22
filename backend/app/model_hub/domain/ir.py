"""统一内部中间表示（Canonical IR）。

专为“深度思考 + 多轮工具调用签名保真 + 多模态 + 升降级可追溯”设计：
- ThinkingPart 无损保留 Claude signature / Gemini thoughtSignature；
- ChatResponse 与 ChatStreamEvent 附带 RouteTrace，完整还原实际命中模型、Key 与升降级原因。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from app.model_hub.domain.enums import (
    BillingUnit,
    DataResidency,
    EmbedInputKind,
    ModelCapability,
    ModelTier,
    ReasoningEffort,
    UsagePurpose,
)

MessageRole = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True, slots=True)
class TextPart:
    text: str
    cache_ephemeral: bool = False


@dataclass(frozen=True, slots=True)
class ImagePart:
    """支持公网 URL、内网对象存储 s3://key（由网关自动转 Base64）或已内联的 Base64。"""

    url: str | None = None
    storage_key: str | None = None
    base64_data: str | None = None
    mime_type: str = "image/png"


@dataclass(frozen=True, slots=True)
class ThinkingPart:
    """无损承载各厂商思考过程与多轮连续性加密签名（Claude signature / Gemini thoughtSignature）。"""

    text: str
    signature: str | None = None
    provider_protocol: str | None = None


@dataclass(frozen=True, slots=True)
class ToolCallPart:
    id: str
    name: str
    arguments_json: str
    thought_signature: str | None = None


@dataclass(frozen=True, slots=True)
class ToolResultPart:
    tool_call_id: str
    name: str
    content: str
    is_error: bool = False


ContentPart = TextPart | ImagePart | ThinkingPart | ToolCallPart | ToolResultPart


@dataclass(frozen=True, slots=True)
class CanonicalMessage:
    role: MessageRole
    parts: tuple[ContentPart, ...]

    @staticmethod
    def system(text: str, *, cache_ephemeral: bool = False) -> CanonicalMessage:
        return CanonicalMessage(role="system", parts=(TextPart(text, cache_ephemeral),))

    @staticmethod
    def user(text: str, *, images: tuple[ImagePart, ...] = ()) -> CanonicalMessage:
        return CanonicalMessage(role="user", parts=(TextPart(text), *images))

    @staticmethod
    def assistant_text(text: str) -> CanonicalMessage:
        return CanonicalMessage(role="assistant", parts=(TextPart(text),))

    def plain_text(self) -> str:
        return "".join(p.text for p in self.parts if isinstance(p, TextPart))


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """平台向模型网关传递的统一工具规格（JSON Schema）。"""

    name: str
    description: str
    input_schema: dict[str, Any]
    strict: bool = False


@dataclass(frozen=True, slots=True)
class ReasoningConfig:
    """统一深度思考控制项（由各驱动翻译为原生参数）。"""

    enabled: bool = True
    effort: ReasoningEffort = ReasoningEffort.MEDIUM
    budget_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class ResponseFormatConfig:
    """统一输出结构化约束（目标模型不支持 json_schema 时由网关自动降级注入指令）。"""

    kind: Literal["text", "json_object", "json_schema"] = "text"
    schema_name: str = "structured_output"
    json_schema: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class AttributionContext:
    """计量归因与路由亲和上下文（关联智能体、部门、用户、会话、运行与合规边界）。

    kb_id、document_id、purpose 只进计量流水，不影响路由；由知识库等调用方填写。
    """

    agent_id: str | None = None
    agent_version_id: str | None = None
    user_id: str | None = None
    department_id: str | None = None
    conversation_id: str | None = None
    run_id: str | None = None
    max_data_residency: DataResidency = DataResidency.DOMESTIC
    prefer_tier: ModelTier | None = None
    budget_soft_exceeded: bool = False
    kb_id: str | None = None
    document_id: str | None = None
    purpose: UsagePurpose | None = None


@dataclass(frozen=True, slots=True)
class ChatRequest:
    """统一对话/推理请求对象。"""

    model_or_route: str
    messages: tuple[CanonicalMessage, ...]
    tools: tuple[ToolSpec, ...] = ()
    tool_choice: Literal["auto", "none", "required"] | str = "auto"
    fallback_models: tuple[str, ...] = ()
    temperature: float | None = None
    top_p: float | None = None
    max_output_tokens: int | None = None
    stop: tuple[str, ...] = ()
    reasoning: ReasoningConfig | None = None
    response_format: ResponseFormatConfig = field(default_factory=ResponseFormatConfig)
    previous_response_id: str | None = None
    extra_params: dict[str, Any] = field(default_factory=dict)
    attribution: AttributionContext = field(default_factory=AttributionContext)

    def required_capabilities(self) -> set[ModelCapability]:
        caps: set[ModelCapability] = {ModelCapability.TEXT}
        if self.tools:
            caps.add(ModelCapability.TOOL_CALL)
        for msg in self.messages:
            for part in msg.parts:
                if isinstance(part, ImagePart):
                    caps.add(ModelCapability.VISION)
        if self.reasoning is not None and self.reasoning.enabled:
            caps.add(ModelCapability.REASONING)
        return caps


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """统一资源消耗统计（兼容四维 Token 与音频秒数/字符/页数/张数等非 Token 计量）。"""

    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_input_tokens: int = 0
    estimated: bool = False
    billing_unit: BillingUnit = BillingUnit.TOKENS
    unit_quantity: float = 0.0
    extra_metrics: dict[str, float] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens + self.reasoning_tokens


@dataclass(frozen=True, slots=True)
class RouteDecisionTrace:
    """完整记录本次调用的选路、换 Key、换节点或升降级决策轨迹（满足第 3 章可追溯目标）。"""

    requested_target: str
    resolved_model_id: str
    resolved_model_name: str
    provider_id: str
    credential_id: str | None
    endpoint_url: str
    transition: Literal["direct", "upgraded", "degraded", "key_failover", "endpoint_failover"] = (
        "direct"
    )
    reason: str | None = None
    attempts: int = 1


@dataclass(frozen=True, slots=True)
class ChatResponse:
    message: CanonicalMessage
    finish_reason: Literal["stop", "tool_calls", "length", "content_filter", "unknown"]
    usage: TokenUsage
    cost_cny: float
    latency_ms: float
    ttft_ms: float | None
    route_trace: RouteDecisionTrace
    upstream_response_id: str | None = None

    @property
    def text(self) -> str:
        return self.message.plain_text()

    @property
    def reasoning_text(self) -> str:
        return "".join(p.text for p in self.message.parts if isinstance(p, ThinkingPart))

    @property
    def tool_calls(self) -> tuple[ToolCallPart, ...]:
        return tuple(p for p in self.message.parts if isinstance(p, ToolCallPart))


StreamEventKind = Literal[
    "stream.start",
    "reasoning.delta",
    "text.delta",
    "tool_call.delta",
    "tool_call.done",
    "stream.end",
]


@dataclass(frozen=True, slots=True)
class ChatStreamEvent:
    """统一流式事件结构。"""

    kind: StreamEventKind
    text_delta: str = ""
    signature: str | None = None
    tool_call: ToolCallPart | None = None
    tool_call_index: int | None = None
    response: ChatResponse | None = None
    route_trace: RouteDecisionTrace | None = None


@dataclass(frozen=True, slots=True)
class EmbedRequest:
    space_id: int
    texts: tuple[str, ...]
    input_kind: EmbedInputKind = EmbedInputKind.DOCUMENT
    attribution: AttributionContext = field(default_factory=AttributionContext)


@dataclass(frozen=True, slots=True)
class EmbedResponse:
    space_id: int
    dims: int
    vectors: tuple[tuple[float, ...], ...]
    usage: TokenUsage
    cost_cny: float
    cache_hits: int
    latency_ms: float


@dataclass(frozen=True, slots=True)
class RerankItem:
    index: int
    relevance_score: float


@dataclass(frozen=True, slots=True)
class RerankRequest:
    model_or_route: str
    query: str
    documents: tuple[str, ...]
    top_n: int | None = None
    fallback_models: tuple[str, ...] = ()
    attribution: AttributionContext = field(default_factory=AttributionContext)


@dataclass(frozen=True, slots=True)
class RerankResponse:
    items: tuple[RerankItem, ...]
    usage: TokenUsage
    cost_cny: float
    latency_ms: float
    route_trace: RouteDecisionTrace
