"""大模型节点（docs/design/agent-v1.md 第 3.2、16 节）。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    BOTH_KINDS,
    FALLBACK_MODELS_MAX,
    HISTORY_TURNS_MAX,
    OUTPUT_TOKENS_DEFAULT,
    OUTPUT_TOKENS_MAX,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    RefSite,
    TemplateSite,
    declared_outputs,
    out_handle,
    value_ref_sites,
)
from app.agent.dsl.types import (
    DslModel,
    FieldDecl,
    ModelOrRoute,
    ModelSelection,
    Ref,
    Template,
    VarType,
)
from app.agent.enums import AgentKind

LLM_JSON_FIELDS_MAX = 20
LLM_JSON_FIELD_TYPES = frozenset(
    {
        VarType.STRING,
        VarType.NUMBER,
        VarType.BOOLEAN,
        VarType.ARRAY_STRING,
        VarType.ARRAY_NUMBER,
        VarType.OBJECT,
    }
)
LLM_TEXT_OUTPUT = OutputDecl("text", VarType.STRING)
# JSON 字段各出一个同名输出，不能和固定的 text 重名
LLM_JSON_RESERVED_NAMES = frozenset({LLM_TEXT_OUTPUT.name})


class TextResponseFormat(DslModel):
    """输出纯文本。"""

    kind: Literal["text"]


class JsonResponseFormat(DslModel):
    """按字段声明输出 JSON，每个字段再出一个同名输出。要求模型支持结构化输出。"""

    kind: Literal["json"]
    fields: list[FieldDecl] = Field(default_factory=list, max_length=LLM_JSON_FIELDS_MAX)


type ResponseFormat = Annotated[
    TextResponseFormat | JsonResponseFormat, Field(discriminator="kind")
]


class LlmConfig(DslModel):
    """大模型节点的配置。"""

    model: ModelSelection = Field(default_factory=ModelSelection)
    fallback_models: list[ModelOrRoute] = Field(
        default_factory=list, max_length=FALLBACK_MODELS_MAX
    )
    system_prompt: Template = Field(default="", description="只能引用 sys.*")
    prompt: Template = Field(default="", description="用户消息")
    context: Ref | None = Field(default=None, description="上游知识检索的 result，放进资料区")
    history_turns: int = Field(default=0, le=HISTORY_TURNS_MAX, description="只有对话型能大于 0")
    response_format: ResponseFormat = Field(default_factory=lambda: TextResponseFormat(kind="text"))
    max_output_tokens: int = Field(default=OUTPUT_TOKENS_DEFAULT, le=OUTPUT_TOKENS_MAX)


class LlmNode(NodeBase):
    """大模型节点。"""

    type: Literal[NodeType.LLM]
    config: LlmConfig = Field(default_factory=LlmConfig)


def llm_outputs(config: LlmConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    """text 是模型的原始输出；kind = json 时再加每个字段一个同名输出。"""
    response = config.response_format
    if isinstance(response, JsonResponseFormat):
        return (LLM_TEXT_OUTPUT, *declared_outputs(response.fields))
    return (LLM_TEXT_OUTPUT,)


def llm_ref_sites(config: LlmConfig) -> tuple[RefSite, ...]:
    return value_ref_sites("/config/context", config.context)


def llm_template_sites(config: LlmConfig) -> tuple[TemplateSite, ...]:
    return (
        TemplateSite("/config/system_prompt", config.system_prompt, sys_only=True),
        TemplateSite("/config/prompt", config.prompt),
    )


LLM_SPEC = NodeSpec(
    type=NodeType.LLM,
    node_model=LlmNode,
    config_model=LlmConfig,
    kinds=BOTH_KINDS,
    milestone="M2.1",
    supports_error_policy=True,
    outputs=llm_outputs,
    handles=out_handle,
    ref_sites=llm_ref_sites,
    template_sites=llm_template_sites,
)
