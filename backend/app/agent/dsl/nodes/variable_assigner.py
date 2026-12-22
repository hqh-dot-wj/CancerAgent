"""变量赋值节点（docs/design/agent-v1.md 第 3.2 节）：只有对话型能用。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    CHAT_ONLY,
    NodeBase,
    NodeSpec,
    NodeType,
    RefSite,
    no_outputs,
    no_template_sites,
    out_handle,
    value_ref_sites,
)
from app.agent.dsl.types import DslModel, ValueOrRef, VarName

ASSIGNMENTS_MAX = 20

AssignOp = Literal["set", "append", "clear"]


class VariableAssignment(DslModel):
    """一项赋值。append 只用于数组；clear 时不填 value。"""

    variable: VarName | None = Field(default=None, description="会话变量名")
    op: AssignOp = "set"
    value: ValueOrRef | None = None


class VariableAssignerConfig(DslModel):
    """变量赋值的配置。先写进暂存区，本轮运行成功结束时才写回会话。"""

    items: list[VariableAssignment] = Field(default_factory=list, max_length=ASSIGNMENTS_MAX)


class VariableAssignerNode(NodeBase):
    """变量赋值节点。"""

    type: Literal[NodeType.VARIABLE_ASSIGNER]
    config: VariableAssignerConfig = Field(default_factory=VariableAssignerConfig)


def variable_assigner_ref_sites(config: VariableAssignerConfig) -> tuple[RefSite, ...]:
    sites: list[RefSite] = []
    for index, item in enumerate(config.items):
        sites.extend(value_ref_sites(f"/config/items/{index}/value", item.value))
    return tuple(sites)


VARIABLE_ASSIGNER_SPEC = NodeSpec(
    type=NodeType.VARIABLE_ASSIGNER,
    node_model=VariableAssignerNode,
    config_model=VariableAssignerConfig,
    kinds=CHAT_ONLY,
    milestone="M2.1",
    supports_error_policy=False,
    outputs=no_outputs,
    handles=out_handle,
    ref_sites=variable_assigner_ref_sites,
    template_sites=no_template_sites,
)
