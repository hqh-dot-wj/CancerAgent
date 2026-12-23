"""智能体节点（docs/design/agent-v1.md 第 3.2、15 节，store-v1.md 10.3）。

运行框架有两个版本：agent-loop/1，以及能带技能的 agent-loop/2。已有的草稿和已发布的版本
按自己写的版本跑。
"""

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
    VarName,
    VarType,
)
from app.agent.enums import AgentKind
from app.knowledge.schemas.common import RetrievalOptions

AgentHarness = Literal["agent-loop/1", "agent-loop/2"]
# 配置里没写 harness 时按它读。不能改成新版本：等于默认值的字段不进 graph_hash，改了以后
# 已有的草稿、版本会换一个框架跑，哈希也对不上
AGENT_HARNESS: AgentHarness = "agent-loop/1"
# 能带技能的版本：新建的智能体节点显式写上它，技能节点固定用它
SKILL_HARNESS: AgentHarness = "agent-loop/2"

TOOL_BINDINGS_MAX = 10
# 智能体当工具（第 28.1 节）
AGENT_TOOLS_MAX = 10
AGENT_TOOL_DESCRIPTION_MAX_LENGTH = 500
# 一个智能体节点带的技能（store-v1.md 10.3）
SKILL_BINDINGS_MAX = 5
NO_HIT_TEXT_MAX_LENGTH = 2000
MAX_STEPS_DEFAULT = 8
MAX_STEPS_MAX = 20
MAX_TOOL_CALLS_DEFAULT = 10
MAX_TOOL_CALLS_MAX = 50

AGENT_OUTPUTS = (
    OutputDecl("text", VarType.STRING),
    OutputDecl("citations", VarType.ARRAY_OBJECT),
)
# 技能的产出文件：agent-loop/2 才有，没绑技能时恒为空数组
SKILL_FILES_OUTPUT = OutputDecl("files", VarType.ARRAY_FILE)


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


class AgentTool(DslModel):
    """把另一个已发布的智能体当作一个函数交给模型（第 28.1 节）。

    name 是给模型的函数名：匹配 ^[a-z][a-z0-9_]{0,31}$、不含 __（工具的函数名都带 __），
    同一节点里不重复，由校验查。参数按目标的输入生成，目标的版本在发布时锁定，
    存进快照的 subflows，调用点是「节点 id/目标智能体 id」。
    """

    agent_id: ResourceId = Field(default="", description="目标智能体的 ID")
    name: VarName = Field(default="", description="给模型的函数名")
    description: str = Field(
        default="",
        max_length=AGENT_TOOL_DESCRIPTION_MAX_LENGTH,
        description="给模型看的说明；为空时用目标智能体的说明，说明也为空时用名称",
    )


class AgentConfig(DslModel):
    """智能体节点的配置。工具绑定从 M2.3 起、智能体工具从 M2.4 起才能填；
    技能从 M4 起，要用 agent-loop/2。"""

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
    skill_binding_ids: list[ResourceId] = Field(
        default_factory=list, max_length=SKILL_BINDINGS_MAX, description="技能的绑定"
    )
    agent_tools: list[AgentTool] = Field(default_factory=list, max_length=AGENT_TOOLS_MAX)
    history_turns: int = Field(default=0, le=HISTORY_TURNS_MAX, description="只有对话型能大于 0")
    limits: AgentLimits = Field(default_factory=AgentLimits)


class AgentNode(NodeBase):
    """智能体节点。"""

    type: Literal[NodeType.AGENT]
    config: AgentConfig = Field(default_factory=AgentConfig)


def agent_outputs(config: AgentConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    if config.harness == SKILL_HARNESS:
        return (*AGENT_OUTPUTS, SKILL_FILES_OUTPUT)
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
