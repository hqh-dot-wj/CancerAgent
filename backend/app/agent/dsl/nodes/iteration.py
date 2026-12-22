"""迭代节点（docs/design/agent-v1.md 第 3.4、28.1 节）。

对 items 里的每一项，在容器作用域里把内部子图跑一遍，按项的顺序收集 output 引用的值。

- 出口：body 连向内部的第一个节点，out 连向容器之后；
- 容器变量：item（items 的元素类型）、index（number，从 0 起）；
- output 引用容器内节点的输出，每轮跑完时取值：在 body_ref_sites 里，不在 ref_sites 里；
- 输出 output 的类型跟着被收集的输出走：outputs 记 None，derived_outputs 算出数组类型。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    BOTH_KINDS,
    CONTAINER_INDEX,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    RefSite,
    TypeOf,
    container_handles,
    no_template_sites,
    value_ref_sites,
)
from app.agent.dsl.types import DslModel, Ref, VarType, array_of, element_of
from app.agent.enums import AgentKind

ITERATION_PARALLELISM_MAX = 10
# 运行时 items 超过这么多项，节点失败（ITERATION_TOO_MANY_ITEMS）
ITERATION_ITEMS_MAX = 100
ITERATION_OUTPUT = "output"
ITERATION_ITEM = "item"

OnItemError = Literal["terminate", "skip", "null"]


class IterationConfig(DslModel):
    """迭代节点的配置。items、output 发布前要选，缺了报 FIELD_REQUIRED。"""

    items: Ref | None = Field(default=None, description="引用一个数组，最多 100 项")
    parallelism: int = Field(default=1, ge=1, le=ITERATION_PARALLELISM_MAX)
    output: Ref | None = Field(
        default=None, description="容器内某个节点的一个输出，每项跑完收集起来"
    )
    on_item_error: OnItemError = Field(
        default="terminate", description="某一项出错时：终止、丢掉这一项、这一项记为 null"
    )


class IterationNode(NodeBase):
    """迭代节点。"""

    type: Literal[NodeType.ITERATION]
    config: IterationConfig = Field(default_factory=IterationConfig)


def iteration_outputs(config: IterationConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    """类型跟着被收集的输出走，记作 None。"""
    return (OutputDecl(ITERATION_OUTPUT, None),)


def iteration_derived_outputs(config: IterationConfig, type_of: TypeOf) -> tuple[OutputDecl, ...]:
    """被收集的是非数组的已知类型 T 时为 array[T]，否则推不出来。"""
    collected = None if config.output is None else type_of(config.output)
    output_type = None if collected is None else array_of(collected)
    return (OutputDecl(ITERATION_OUTPUT, output_type),)


def iteration_container_variables(
    config: IterationConfig, type_of: TypeOf
) -> tuple[OutputDecl, ...]:
    items = None if config.items is None else type_of(config.items)
    item_type = None if items is None else element_of(items)
    return (OutputDecl(ITERATION_ITEM, item_type), OutputDecl(CONTAINER_INDEX, VarType.NUMBER))


def iteration_ref_sites(config: IterationConfig) -> tuple[RefSite, ...]:
    return value_ref_sites("/config/items", config.items)


def iteration_body_ref_sites(config: IterationConfig) -> tuple[RefSite, ...]:
    return value_ref_sites("/config/output", config.output)


ITERATION_SPEC = NodeSpec(
    type=NodeType.ITERATION,
    node_model=IterationNode,
    config_model=IterationConfig,
    kinds=BOTH_KINDS,
    milestone="M2.4",
    supports_error_policy=False,
    outputs=iteration_outputs,
    handles=container_handles,
    ref_sites=iteration_ref_sites,
    template_sites=no_template_sites,
    derived_outputs=iteration_derived_outputs,
    container_variables=iteration_container_variables,
    body_ref_sites=iteration_body_ref_sites,
)
