"""条件分支节点（docs/design/agent-v1.md 第 2.7、3.2 节）。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.agent.dsl.conditions import Condition
from app.agent.dsl.node_base import (
    BOTH_KINDS,
    NodeBase,
    NodeSpec,
    NodeType,
    RefSite,
    condition_ref_sites,
    no_outputs,
    no_template_sites,
)
from app.agent.dsl.types import HANDLE_ELSE, DslModel, HandleName

IF_ELSE_CASES_MAX = 10


class IfElseCase(DslModel):
    """一个分支：条件成立时走出口 id。id 不能用保留的出口名。"""

    id: HandleName
    condition: Condition = Field(default_factory=Condition)


class IfElseConfig(DslModel):
    """按顺序判断各个分支，第一个成立的走对应出口，都不成立走 else。"""

    cases: list[IfElseCase] = Field(default_factory=list, max_length=IF_ELSE_CASES_MAX)


class IfElseNode(NodeBase):
    """条件分支节点。"""

    type: Literal[NodeType.IF_ELSE]
    config: IfElseConfig = Field(default_factory=IfElseConfig)


def if_else_handles(config: IfElseConfig) -> tuple[str, ...]:
    return (*(case.id for case in config.cases), HANDLE_ELSE)


def if_else_ref_sites(config: IfElseConfig) -> tuple[RefSite, ...]:
    sites: list[RefSite] = []
    for index, case in enumerate(config.cases):
        sites.extend(condition_ref_sites(f"/config/cases/{index}/condition", case.condition))
    return tuple(sites)


IF_ELSE_SPEC = NodeSpec(
    type=NodeType.IF_ELSE,
    node_model=IfElseNode,
    config_model=IfElseConfig,
    kinds=BOTH_KINDS,
    milestone="M2.1",
    supports_error_policy=False,
    outputs=no_outputs,
    handles=if_else_handles,
    ref_sites=if_else_ref_sites,
    template_sites=no_template_sites,
)
