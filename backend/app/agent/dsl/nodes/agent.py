"""智能体节点（docs/design/agent-v1.md 第 3.2、15 节）：运行框架 agent-loop/1。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    BOTH_KINDS,
    FALLBACK_MODELS_MAX,
    HISTORY_TURNS_MAX,
    KB_IDS_MAX,
    OUTPUT_TOKENS_DEFAULT,
    OUTPUT_TOKENS_MAX,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    RefSite,
    TemplateSite,
    default_retrieval_options,
    out_handle,
    value_ref_sites,
)
from app.agent.dsl.types import (
    DslModel,
    ModelOrRoute,
    ModelSelection,
    Ref,
    ResourceId,
    Template,
    VarType,
)
from app.agent.enums import AgentKind
from app.knowledge.schemas.common import RetrievalOptions

AgentHarness = Literal["agent-loop/1"]
AGENT_HARNESS: AgentHarness = "agent-loop/1"

TOOL_BINDINGS_MAX = 10
NO_HIT_TEXT_MAX_LENGTH = 2000
MAX_STEPS_DEFAULT = 8
MAX_STEPS_MAX = 20
MAX_TOOL_CALLS_DEFAULT = 10
MAX_TOOL_CALLS_MAX = 50

AGENT_OUTPUTS = (
    OutputDecl("text", VarType.STRING),
    OutputDecl("citations", VarType.ARRAY_OBJECT),
)


class AgentLimits(DslModel):
    """每次执行的上限。max_output_tokens 实际不超过所选模型自己的上限。"""

    max_steps: int = Field(default=MAX_STEPS_DEFAULT, le=MAX_STEPS_MAX)
    max_tool_calls: int = Field(default=MAX_TOOL_CALLS_DEFAULT, le=MAX_TOOL_CALLS_MAX)
    max_output_tokens: int = Field(default=OUTPUT_TOKENS_DEFAULT, le=OUTPUT_TOKENS_MAX)


class NoHitFixedReply(DslModel):
    """没检索到内容时直接回复这段文字，不调模型。"""

    mode: Literal["fixed_reply"]
    text: str = Field(default="", max_length=NO_HIT_TEXT_MAX_LENGTH)


class NoHitAllowModel(DslModel):
    """没检索到内容时照常调模型。"""

    mode: Literal["allow_model"]


type NoHitPolicy = Annotated[NoHitFixedReply | NoHitAllowModel, Field(discriminator="mode")]


class AgentKnowledge(DslModel):
    """自带检索。query 为空串时，用节点的 query 渲染出的文本检索。"""

    kb_ids: list[ResourceId] = Field(default_factory=list, max_length=KB_IDS_MAX)
    query: Template = ""
    options: RetrievalOptions = Field(default_factory=default_retrieval_options)
    no_hit_policy: NoHitPolicy = Field(default_factory=lambda: NoHitFixedReply(mode="fixed_reply"))


class AgentConfig(DslModel):
    """智能体节点的配置。工具绑定从 M2.3 起才能填。"""

    harness: AgentHarness = AGENT_HARNESS
    model: ModelSelection = Field(default_factory=ModelSelection)
    fallback_models: list[ModelOrRoute] = Field(
        default_factory=list, max_length=FALLBACK_MODELS_MAX
    )
    system_prompt: Template = Field(default="", description="只能引用 sys.*")
    query: Template = Field(default="", description="这一轮的用户消息")
    context: Ref | None = Field(default=None, description="上游知识检索的 result，放进资料区")
    knowledge: AgentKnowledge | None = None
    tool_binding_ids: list[ResourceId] = Field(default_factory=list, max_length=TOOL_BINDINGS_MAX)
    history_turns: int = Field(default=0, le=HISTORY_TURNS_MAX, description="只有对话型能大于 0")
    limits: AgentLimits = Field(default_factory=AgentLimits)


class AgentNode(NodeBase):
    """智能体节点。"""

    type: Literal[NodeType.AGENT]
    config: AgentConfig = Field(default_factory=AgentConfig)


def agent_outputs(config: AgentConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    return AGENT_OUTPUTS


def agent_ref_sites(config: AgentConfig) -> tuple[RefSite, ...]:
    return value_ref_sites("/config/context", config.context)


def agent_template_sites(config: AgentConfig) -> tuple[TemplateSite, ...]:
    sites = [
        TemplateSite("/config/system_prompt", config.system_prompt, sys_only=True),
        TemplateSite("/config/query", config.query),
    ]
    if config.knowledge is not None:
        sites.append(TemplateSite("/config/knowledge/query", config.knowledge.query))
    return tuple(sites)


AGENT_SPEC = NodeSpec(
    type=NodeType.AGENT,
    node_model=AgentNode,
    config_model=AgentConfig,
    kinds=BOTH_KINDS,
    milestone="M2.1",
    supports_error_policy=True,
    outputs=agent_outputs,
    handles=out_handle,
    ref_sites=agent_ref_sites,
    template_sites=agent_template_sites,
)
