"""开始节点（docs/design/agent-v1.md 第 3.2 节）：运行的输入。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    BOTH_KINDS,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    declared_outputs,
    no_ref_sites,
    no_template_sites,
    out_handle,
)
from app.agent.dsl.types import DslModel, FieldDecl, VarType
from app.agent.enums import AgentKind

START_INPUTS_MAX = 20
START_INPUT_TYPES = frozenset(
    {VarType.STRING, VarType.NUMBER, VarType.BOOLEAN, VarType.ARRAY_STRING}
)
# 对话型固定的两个输出；输入字段不能和它们重名
CHAT_START_OUTPUTS = (
    OutputDecl("query", VarType.STRING),
    OutputDecl("files", VarType.ARRAY_FILE),
)
START_RESERVED_INPUT_NAMES = frozenset(item.name for item in CHAT_START_OUTPUTS)


class StartConfig(DslModel):
    """开始节点的配置。"""

    inputs: list[FieldDecl] = Field(default_factory=list, max_length=START_INPUTS_MAX)


class StartNode(NodeBase):
    """开始节点：id 固定为 start，整张图恰好一个。"""

    id: Literal["start"]
    type: Literal[NodeType.START]
    config: StartConfig = Field(default_factory=StartConfig)


def start_outputs(config: StartConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    """对话型固定有 query、files，再加声明的输入；任务型只有声明的输入。"""
    declared = declared_outputs(config.inputs)
    return (*CHAT_START_OUTPUTS, *declared) if kind == AgentKind.CHAT else declared


START_SPEC = NodeSpec(
    type=NodeType.START,
    node_model=StartNode,
    config_model=StartConfig,
    kinds=BOTH_KINDS,
    milestone="M2.1",
    supports_error_policy=False,
    outputs=start_outputs,
    handles=out_handle,
    ref_sites=no_ref_sites,
    template_sites=no_template_sites,
)
