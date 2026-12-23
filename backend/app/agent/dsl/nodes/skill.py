"""技能节点（docs/design/store-v1.md 第 11 节）：让模型按一个技能的说明做事。

运行框架固定是 agent-loop/2，发布时记进快照的 harness；工具只有这一个技能，一开始就是激活的。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    BOTH_KINDS,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    RefSite,
    TemplateSite,
    out_handle,
    value_ref_sites,
)
from app.agent.dsl.nodes.agent import MAX_TOOL_CALLS_MAX, SKILL_FILES_OUTPUT, AgentLimits
from app.agent.dsl.nodes.llm import LLM_JSON_FIELDS_MAX
from app.agent.dsl.types import DslModel, FieldDecl, ModelSelection, Ref, ResourceId, VarType
from app.agent.enums import AgentKind

SKILL_INSTRUCTION_MAX_LENGTH = 8000
SKILL_TOOL_CALLS_DEFAULT = 20
SKILL_BINDING_PATH = "/config/skill_binding_id"
SKILL_INSTRUCTION_PATH = "/config/instruction"
SKILL_FILES_PATH = "/config/files"

SKILL_TEXT_OUTPUT = OutputDecl("text", VarType.STRING)
SKILL_DATA_OUTPUT = OutputDecl("data", VarType.OBJECT)


class SkillLimits(AgentLimits):
    """每次执行的上限，同智能体节点；工具调用默认多一些，读说明、读文件、跑脚本都算一次。"""

    max_tool_calls: int = Field(default=SKILL_TOOL_CALLS_DEFAULT, le=MAX_TOOL_CALLS_MAX)


class SkillOutputSchema(DslModel):
    """结构化输出：按字段声明，规则同大模型节点的 JSON 输出，合成一个对象放进 data。"""

    fields: list[FieldDecl] = Field(default_factory=list, max_length=LLM_JSON_FIELDS_MAX)


class SkillConfig(DslModel):
    """技能节点的配置。"""

    skill_binding_id: ResourceId = Field(default="", description="智能体的一个技能绑定")
    model: ModelSelection = Field(default_factory=ModelSelection)
    instruction: str = Field(
        default="", max_length=SKILL_INSTRUCTION_MAX_LENGTH, description="模板，作为用户消息"
    )
    files: Ref | None = Field(
        default=None, description="输入文件：引用 file 或 array[file]，写进工作区的 inputs/"
    )
    limits: SkillLimits = Field(default_factory=SkillLimits)
    output_schema: SkillOutputSchema | None = None


class SkillNode(NodeBase):
    """技能节点。"""

    type: Literal[NodeType.SKILL]
    config: SkillConfig = Field(default_factory=SkillConfig)


def skill_outputs(config: SkillConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    """text 是模型各步的文字按顺序拼起来的，同智能体节点；files 是工作区 outputs/ 下的产出；
    设了结构化输出时另有 data。"""
    if config.output_schema is None:
        return (SKILL_TEXT_OUTPUT, SKILL_FILES_OUTPUT)
    return (SKILL_TEXT_OUTPUT, SKILL_FILES_OUTPUT, SKILL_DATA_OUTPUT)


def skill_ref_sites(config: SkillConfig) -> tuple[RefSite, ...]:
    return value_ref_sites(SKILL_FILES_PATH, config.files)


def skill_template_sites(config: SkillConfig) -> tuple[TemplateSite, ...]:
    return (TemplateSite(SKILL_INSTRUCTION_PATH, config.instruction),)


SKILL_SPEC = NodeSpec(
    type=NodeType.SKILL,
    node_model=SkillNode,
    config_model=SkillConfig,
    kinds=BOTH_KINDS,
    milestone="M4",
    supports_error_policy=True,
    outputs=skill_outputs,
    handles=out_handle,
    ref_sites=skill_ref_sites,
    template_sites=skill_template_sites,
)
