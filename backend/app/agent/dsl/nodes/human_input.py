"""人工输入节点（docs/design/agent-v1.md 第 3.3、5.3、14.7 节）。

运行到这里暂停，给发起运行的人一张表单；按点的按钮走对应的出口，超时走 timeout。
不能放在容器里（M2.4 的结构校验查）。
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
    value_ref_sites,
)
from app.agent.dsl.types import (
    DESCRIPTION_MAX_LENGTH,
    FIELD_OPTIONS_MAX,
    HANDLE_TIMEOUT,
    LABEL_MAX_LENGTH,
    DslModel,
    HandleName,
    OptionText,
    Template,
    ValueOrRef,
    VarName,
    VarType,
)
from app.agent.enums import AgentKind

HUMAN_INPUT_FIELDS_MAX = 20
HUMAN_INPUT_ACTIONS_MAX = 5
HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES = 30
HUMAN_INPUT_TIMEOUT_MAX_MINUTES = 10080
HUMAN_INPUT_FIELD_TYPES = frozenset(
    {VarType.STRING, VarType.NUMBER, VarType.BOOLEAN, VarType.ARRAY_STRING}
)
# 点的按钮 id；超时为 timeout。字段不能叫这个名字
HUMAN_INPUT_ACTION_OUTPUT = "action"
HUMAN_INPUT_RESERVED_NAMES = frozenset({HUMAN_INPUT_ACTION_OUTPUT})

ActionStyle = Literal["primary", "default", "danger"]


class HumanInputField(DslModel):
    """表单里的一个字段。和 FieldDecl 一样，只是 default 可以是引用（运行到这里时取值）。"""

    name: VarName = ""
    type: VarType = VarType.STRING
    label: str = Field(default="", max_length=LABEL_MAX_LENGTH)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_LENGTH)
    required: bool = False
    default: ValueOrRef | None = None
    options: list[OptionText] = Field(
        default_factory=list, max_length=FIELD_OPTIONS_MAX, description="只用于 string"
    )
    max_length: int | None = Field(default=None, description="只用于 string")


class HumanInputAction(DslModel):
    """一个按钮：id 就是出口名，不能是 timeout 这类保留名。"""

    id: HandleName
    label: str = Field(default="", max_length=LABEL_MAX_LENGTH)
    style: ActionStyle = "default"


class HumanInputConfig(DslModel):
    """人工输入的配置。按钮至少一个，由发布校验查（FIELD_REQUIRED）。"""

    title: str = Field(default="", max_length=LABEL_MAX_LENGTH, description="表单标题")
    content: Template = Field(default="", description="表单上方显示的内容，比如待审的草稿")
    fields: list[HumanInputField] = Field(default_factory=list, max_length=HUMAN_INPUT_FIELDS_MAX)
    actions: list[HumanInputAction] = Field(
        default_factory=list, max_length=HUMAN_INPUT_ACTIONS_MAX
    )
    timeout_minutes: int = Field(
        default=HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES, ge=1, le=HUMAN_INPUT_TIMEOUT_MAX_MINUTES
    )


class HumanInputNode(NodeBase):
    """人工输入节点。"""

    type: Literal[NodeType.HUMAN_INPUT]
    config: HumanInputConfig = Field(default_factory=HumanInputConfig)


def human_input_outputs(config: HumanInputConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    """每个字段一个同名输出，再加 action。名字还空着的字段不算输出。"""
    fields = tuple(OutputDecl(item.name, item.type) for item in config.fields if item.name)
    return (*fields, OutputDecl(HUMAN_INPUT_ACTION_OUTPUT, VarType.STRING))


def human_input_handles(config: HumanInputConfig) -> tuple[str, ...]:
    """各按钮的 id，最后是 timeout。"""
    return (*(item.id for item in config.actions), HANDLE_TIMEOUT)


def human_input_ref_sites(config: HumanInputConfig) -> tuple[RefSite, ...]:
    sites: list[RefSite] = []
    for index, item in enumerate(config.fields):
        sites.extend(value_ref_sites(f"/config/fields/{index}/default", item.default))
    return tuple(sites)


def human_input_template_sites(config: HumanInputConfig) -> tuple[TemplateSite, ...]:
    return (TemplateSite("/config/content", config.content),)


HUMAN_INPUT_SPEC = NodeSpec(
    type=NodeType.HUMAN_INPUT,
    node_model=HumanInputNode,
    config_model=HumanInputConfig,
    kinds=BOTH_KINDS,
    milestone="M2.3",
    supports_error_policy=False,
    outputs=human_input_outputs,
    handles=human_input_handles,
    ref_sites=human_input_ref_sites,
    template_sites=human_input_template_sites,
)
