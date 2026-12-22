"""模板节点（docs/design/agent-v1.md 第 3.2 节）：渲染一段模板，输出字符串。"""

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
    no_ref_sites,
    out_handle,
)
from app.agent.dsl.types import DslModel, Template, VarType
from app.agent.enums import AgentKind

TEMPLATE_OUTPUTS = (OutputDecl("output", VarType.STRING),)


class TemplateConfig(DslModel):
    """模板节点的配置。"""

    template: Template = ""


class TemplateNode(NodeBase):
    """模板节点。"""

    type: Literal[NodeType.TEMPLATE]
    config: TemplateConfig = Field(default_factory=TemplateConfig)


def template_outputs(config: TemplateConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    return TEMPLATE_OUTPUTS


def template_template_sites(config: TemplateConfig) -> tuple[TemplateSite, ...]:
    return (TemplateSite("/config/template", config.template),)


TEMPLATE_SPEC = NodeSpec(
    type=NodeType.TEMPLATE,
    node_model=TemplateNode,
    config_model=TemplateConfig,
    kinds=BOTH_KINDS,
    milestone="M2.1",
    supports_error_policy=False,
    outputs=template_outputs,
    handles=out_handle,
    ref_sites=no_ref_sites,
    template_sites=template_template_sites,
)
