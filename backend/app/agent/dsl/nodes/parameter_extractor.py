"""参数提取节点（docs/design/agent-v1.md 第 3.2、16 节）。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    BOTH_KINDS,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    TemplateSite,
    declared_outputs,
    no_ref_sites,
    out_handle,
)
from app.agent.dsl.types import DslModel, FieldDecl, ModelSelection, Template, VarType
from app.agent.enums import AgentKind

PARAMETERS_MAX = 20
PARAMETER_TYPES = frozenset(
    {
        VarType.STRING,
        VarType.NUMBER,
        VarType.BOOLEAN,
        VarType.ARRAY_STRING,
        VarType.ARRAY_NUMBER,
    }
)
# 没提取到的必填参数；参数不能和它重名
MISSING_OUTPUT = OutputDecl("missing", VarType.ARRAY_STRING)
PARAMETER_RESERVED_NAMES = frozenset({MISSING_OUTPUT.name})


class ParameterExtractorConfig(DslModel):
    """参数提取的配置。"""

    model: ModelSelection = Field(default_factory=ModelSelection)
    query: Template = ""
    parameters: list[FieldDecl] = Field(default_factory=list, max_length=PARAMETERS_MAX)
    instruction: Template = Field(default="", description="补充说明，只能引用 sys.*")


class ParameterExtractorNode(NodeBase):
    """参数提取节点。"""

    type: Literal[NodeType.PARAMETER_EXTRACTOR]
    config: ParameterExtractorConfig = Field(default_factory=ParameterExtractorConfig)


def parameter_extractor_outputs(
    config: ParameterExtractorConfig, kind: AgentKind
) -> tuple[OutputDecl, ...]:
    """每个参数一个同名输出，没提取到的为 null；另有 missing。"""
    return (*declared_outputs(config.parameters), MISSING_OUTPUT)


def parameter_extractor_template_sites(
    config: ParameterExtractorConfig,
) -> tuple[TemplateSite, ...]:
    return (
        TemplateSite("/config/query", config.query),
        TemplateSite("/config/instruction", config.instruction, sys_only=True),
    )


PARAMETER_EXTRACTOR_SPEC = NodeSpec(
    type=NodeType.PARAMETER_EXTRACTOR,
    node_model=ParameterExtractorNode,
    config_model=ParameterExtractorConfig,
    kinds=BOTH_KINDS,
    milestone="M2.1",
    supports_error_policy=True,
    outputs=parameter_extractor_outputs,
    handles=out_handle,
    ref_sites=no_ref_sites,
    template_sites=parameter_extractor_template_sites,
)
