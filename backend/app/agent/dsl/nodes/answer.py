"""回复节点（docs/design/agent-v1.md 第 3.2、14.6 节）：只有对话型能用，可以有多个。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    CHAT_ONLY,
    NodeBase,
    NodeSpec,
    NodeType,
    TemplateSite,
    no_outputs,
    no_ref_sites,
    out_handle,
)
from app.agent.dsl.types import DslModel, Template


class AnswerConfig(DslModel):
    """回复节点的配置。"""

    text: Template = ""


class AnswerNode(NodeBase):
    """回复节点。"""

    type: Literal[NodeType.ANSWER]
    config: AnswerConfig = Field(default_factory=AnswerConfig)


def answer_template_sites(config: AnswerConfig) -> tuple[TemplateSite, ...]:
    return (TemplateSite("/config/text", config.text),)


ANSWER_SPEC = NodeSpec(
    type=NodeType.ANSWER,
    node_model=AnswerNode,
    config_model=AnswerConfig,
    kinds=CHAT_ONLY,
    milestone="M2.1",
    supports_error_policy=False,
    outputs=no_outputs,
    handles=out_handle,
    ref_sites=no_ref_sites,
    template_sites=answer_template_sites,
)
