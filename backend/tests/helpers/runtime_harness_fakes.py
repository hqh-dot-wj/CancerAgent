"""运行框架和调模型节点的测试替身（docs/design/agent-v1.md 第 21 节）。

- FakeRetrieval：检索门面，按调用顺序记下请求，回预设的段落或抛预设的异常。
- paragraph()：造一个检索结果的段落；routed_response()：带指定路由轨迹的模型回包
  （knowledge_fakes.chat_response 的实际命中模型固定是 fake-model，这里可以指定）。
- node()：按节点注册表把一份配置包成 PlannedNode。
模型中心用 knowledge_fakes.FakeModelHub，NodeContext 用 runtime_fakes.FakeNodeContext。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.agent.dsl import NODE_SPECS, NodeType
from app.agent.enums import AgentKind
from app.knowledge.retrieval import (
    RetrievalRequest,
    RetrievalResult,
    RetrievalTrace,
    RetrievedParagraph,
)
from app.model_hub.domain import (
    CanonicalMessage,
    ChatResponse,
    ContentPart,
    RouteDecisionTrace,
    TextPart,
    ThinkingPart,
    TokenUsage,
    ToolCallPart,
)
from app.runtime.engine.context import PlannedNode
from tests.helpers.runtime_fakes import planned

KB_ID = "0193f0aa-0000-7000-8000-000000000001"
OTHER_KB_ID = "0193f0aa-0000-7000-8000-000000000002"


def node(
    node_type: NodeType,
    config: dict[str, Any] | None = None,
    *,
    node_id: str | None = None,
    kind: AgentKind = AgentKind.CHAT,
) -> PlannedNode:
    """配置按 DSL 的 JSON 写；节点 id 默认就是类型名。"""
    raw = {"id": node_id or node_type.value, "type": node_type.value, "config": config or {}}
    dsl_node: Any = NODE_SPECS[node_type].node_model.model_validate(raw)
    return planned(dsl_node, kind)


def paragraph(
    content: str,
    *,
    document_name: str = "员工手册",
    title_path: Sequence[str] = ("第三章", "请假"),
    kb_id: str = KB_ID,
    paragraph_id: uuid.UUID | None = None,
    rerank_score: float | None = 0.9,
    rrf_score: float = 0.03,
    page_start: int | None = 3,
) -> RetrievedParagraph:
    return RetrievedParagraph(
        paragraph_id=paragraph_id or uuid.uuid4(),
        kb_id=uuid.UUID(kb_id),
        document_id=uuid.uuid4(),
        document_name=document_name,
        title_path=tuple(title_path),
        content=content,
        page_start=page_start,
        page_end=page_start,
        chunk_ids=(uuid.uuid4(),),
        rrf_score=rrf_score,
        rerank_score=rerank_score,
        vector_distance=0.2,
        token_count=len(content),
        content_sha="sha-" + content[:8],
    )


@dataclass
class FakeRetrieval:
    """检索门面的替身：error 设了就抛，否则回 paragraphs。"""

    paragraphs: tuple[RetrievedParagraph, ...] = ()
    error: Exception | None = None
    requests: list[RetrievalRequest] = field(default_factory=list)

    async def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        trace = RetrievalTrace(total_ms=1.5, rewritten_queries=("改写后的问题",))
        return RetrievalResult(paragraphs=self.paragraphs, trace=trace)


def routed_response(
    text: str = "",
    *,
    model_id: str = "mdl_main",
    requested: str | None = None,
    tokens_in: int = 0,
    tokens_out: int = 0,
    reasoning_tokens: int = 0,
    cost_cny: float = 0.0,
    transition: Literal["direct", "upgraded", "degraded"] = "direct",
    reason: str | None = None,
    thinking: str = "",
    tool_calls: Sequence[ToolCallPart] = (),
    finish_reason: Literal["stop", "tool_calls", "length", "content_filter"] = "stop",
) -> ChatResponse:
    parts: list[ContentPart] = []
    if thinking:
        parts.append(ThinkingPart(thinking))
    if text:
        parts.append(TextPart(text))
    parts.extend(tool_calls)
    trace = RouteDecisionTrace(
        requested_target=requested or model_id,
        resolved_model_id=model_id,
        resolved_model_name=f"{model_id}-name",
        provider_id="prv_fake",
        credential_id="cred_secret",
        endpoint_url="https://internal.example/v1",
        transition=transition,
        reason=reason,
        attempts=2 if transition != "direct" else 1,
    )
    return ChatResponse(
        message=CanonicalMessage(role="assistant", parts=tuple(parts)),
        finish_reason=finish_reason,
        usage=TokenUsage(
            input_tokens=tokens_in, output_tokens=tokens_out, reasoning_tokens=reasoning_tokens
        ),
        cost_cny=cost_cny,
        latency_ms=1.0,
        ttft_ms=None,
        route_trace=trace,
    )
