"""问题分类节点（docs/design/agent-v1.md 第 3.2、16 节）。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    BOTH_KINDS,
    HISTORY_TURNS_MAX,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    TemplateSite,
    no_ref_sites,
)
from app.agent.dsl.types import (
    DESCRIPTION_MAX_LENGTH,
    LABEL_MAX_LENGTH,
    DslModel,
    HandleName,
    ModelSelection,
    Template,
    VarType,
)
from app.agent.enums import AgentKind

CLASSES_MAX = 20
QUESTION_CLASSIFIER_OUTPUTS = (
    OutputDecl("class_id", VarType.STRING),
    OutputDecl("class_name", VarType.STRING),
)


class QuestionClass(DslModel):
    """一个类别：id 就是出口名。名称和说明是搭建者写的常量，放进系统消息。"""

    id: HandleName
    name: str = Field(default="", max_length=LABEL_MAX_LENGTH)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_LENGTH)


class QuestionClassifierConfig(DslModel):
    """问题分类的配置。模型的输出不在类别里时节点失败（CLASSIFIER_NO_MATCH）。"""

    model: ModelSelection = Field(default_factory=ModelSelection)
    query: Template = ""
    classes: list[QuestionClass] = Field(default_factory=list, max_length=CLASSES_MAX)
    instruction: Template = Field(default="", description="补充说明，只能引用 sys.*")
    history_turns: int = Field(default=0, le=HISTORY_TURNS_MAX, description="只有对话型能大于 0")


class QuestionClassifierNode(NodeBase):
    """问题分类节点。"""

    type: Literal[NodeType.QUESTION_CLASSIFIER]
    config: QuestionClassifierConfig = Field(default_factory=QuestionClassifierConfig)


def question_classifier_outputs(
    config: QuestionClassifierConfig, kind: AgentKind
) -> tuple[OutputDecl, ...]:
    return QUESTION_CLASSIFIER_OUTPUTS


def question_classifier_handles(config: QuestionClassifierConfig) -> tuple[str, ...]:
    return tuple(item.id for item in config.classes)


def question_classifier_template_sites(
    config: QuestionClassifierConfig,
) -> tuple[TemplateSite, ...]:
    return (
        TemplateSite("/config/query", config.query),
        TemplateSite("/config/instruction", config.instruction, sys_only=True),
    )


QUESTION_CLASSIFIER_SPEC = NodeSpec(
    type=NodeType.QUESTION_CLASSIFIER,
    node_model=QuestionClassifierNode,
    config_model=QuestionClassifierConfig,
    kinds=BOTH_KINDS,
    milestone="M2.1",
    supports_error_policy=True,
    outputs=question_classifier_outputs,
    handles=question_classifier_handles,
    ref_sites=no_ref_sites,
    template_sites=question_classifier_template_sites,
)
