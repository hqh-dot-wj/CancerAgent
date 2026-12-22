"""聚合节点（docs/design/agent-v1.md 第 3.4、28.1 节）。

把几条分支上的同类型变量合成一个：

- first：取第一个有值的，用于条件分支汇合，输出类型同 refs；
- all：收集所有有值的成数组，用于并行分支汇合，所以 refs 不能是数组类型。

输出类型跟着 refs 走：outputs 记 None，derived_outputs 按第一个引用的类型算。
refs 至少 2 个、类型都一样，由校验查。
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
    TypeOf,
    no_template_sites,
    out_handle,
)
from app.agent.dsl.types import DslModel, Ref, VarName, VarType, array_of
from app.agent.enums import AgentKind

AGGREGATOR_GROUPS_MAX = 10
AGGREGATOR_REFS_MIN = 2
AGGREGATOR_REFS_MAX = 10
AGGREGATOR_DEFAULT_GROUP = "output"

AggregateMode = Literal["first", "all"]


class AggregatorGroup(DslModel):
    """一组：每组一个同名输出。"""

    name: VarName = ""
    mode: AggregateMode = "first"
    refs: list[Ref] = Field(default_factory=list, max_length=AGGREGATOR_REFS_MAX)


def _default_groups() -> list[AggregatorGroup]:
    return [AggregatorGroup(name=AGGREGATOR_DEFAULT_GROUP)]


class AggregatorConfig(DslModel):
    """聚合节点的配置。默认一组 output，取第一个有值的。"""

    groups: list[AggregatorGroup] = Field(
        default_factory=_default_groups, max_length=AGGREGATOR_GROUPS_MAX
    )


class AggregatorNode(NodeBase):
    """聚合节点。"""

    type: Literal[NodeType.AGGREGATOR]
    config: AggregatorConfig = Field(default_factory=AggregatorConfig)


def aggregator_outputs(config: AggregatorConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    """类型跟着 refs 走，记作 None。名字还空着的组不算。"""
    return tuple(OutputDecl(group.name, None) for group in config.groups if group.name)


def group_type(group: AggregatorGroup, type_of: TypeOf) -> VarType | None:
    """first 同第一个引用的类型，all 是它的数组；推不出来、或者 all 收集的是数组时为 None。"""
    first = type_of(group.refs[0]) if group.refs else None
    if first is None or group.mode == "first":
        return first
    return array_of(first)


def aggregator_derived_outputs(config: AggregatorConfig, type_of: TypeOf) -> tuple[OutputDecl, ...]:
    return tuple(
        OutputDecl(group.name, group_type(group, type_of)) for group in config.groups if group.name
    )


def aggregator_ref_sites(config: AggregatorConfig) -> tuple[RefSite, ...]:
    return tuple(
        RefSite(f"/config/groups/{group_index}/refs/{ref_index}", ref)
        for group_index, group in enumerate(config.groups)
        for ref_index, ref in enumerate(group.refs)
    )


AGGREGATOR_SPEC = NodeSpec(
    type=NodeType.AGGREGATOR,
    node_model=AggregatorNode,
    config_model=AggregatorConfig,
    kinds=BOTH_KINDS,
    milestone="M2.4",
    supports_error_policy=False,
    outputs=aggregator_outputs,
    handles=out_handle,
    ref_sites=aggregator_ref_sites,
    template_sites=no_template_sites,
    derived_outputs=aggregator_derived_outputs,
)
