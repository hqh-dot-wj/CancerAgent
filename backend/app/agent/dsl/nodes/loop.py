"""循环节点（docs/design/agent-v1.md 第 3.4、28.1 节）。

在容器作用域里一轮一轮地跑内部子图，最多 max_iterations 轮。

- 出口：body 连向内部的第一个节点，out 连向容器之后；
- 容器变量：index（number，从 0 起）和各循环变量；
- 每轮跑完，先按 updates 的顺序更新循环变量，再判断 break_condition，成立就结束；
  这两处的引用在 body_ref_sites 里，可以引用容器内的全部节点；
- 输出：各循环变量的最终值，加 iterations（跑了几轮）。到了 max_iterations 照常结束，不算失败。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.agent.dsl.conditions import Condition
from app.agent.dsl.node_base import (
    BOTH_KINDS,
    CONTAINER_INDEX,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    RefSite,
    TypeOf,
    condition_ref_sites,
    container_handles,
    no_template_sites,
    value_ref_sites,
)
from app.agent.dsl.types import DslModel, Ref, ValueOrRef, VarName, VarType
from app.agent.enums import AgentKind

LOOP_ITERATIONS_DEFAULT = 10
LOOP_ITERATIONS_MAX = 100
LOOP_VARIABLES_MAX = 10
LOOP_UPDATES_MAX = 10
LOOP_ITERATIONS_OUTPUT = "iterations"
# 循环变量的名字不能和容器变量 index、输出 iterations 撞上
LOOP_RESERVED_NAMES = frozenset({CONTAINER_INDEX, LOOP_ITERATIONS_OUTPUT})
# 循环变量不能是文件：初值只能是常量或引用，文件没有常量写法
LOOP_VARIABLE_TYPES = frozenset(VarType) - {VarType.FILE, VarType.ARRAY_FILE}


class LoopVariable(DslModel):
    """一个循环变量。名字、类型由校验查（第 28.1 节）。"""

    name: VarName = ""
    type: VarType = VarType.STRING
    initial: ValueOrRef | None = Field(default=None, description="初值，常量或引用；不填为 null")


class LoopUpdate(DslModel):
    """每轮跑完后把 value 写给循环变量 variable。"""

    variable: VarName = ""
    value: Ref | None = Field(default=None, description="容器内节点的输出，或容器变量")


class LoopConfig(DslModel):
    """循环节点的配置。"""

    max_iterations: int = Field(default=LOOP_ITERATIONS_DEFAULT, ge=1, le=LOOP_ITERATIONS_MAX)
    variables: list[LoopVariable] = Field(default_factory=list, max_length=LOOP_VARIABLES_MAX)
    break_condition: Condition | None = Field(
        default=None, description="每轮跑完、更新循环变量以后判断，成立就结束；不填一直跑到上限"
    )
    updates: list[LoopUpdate] = Field(default_factory=list, max_length=LOOP_UPDATES_MAX)


class LoopNode(NodeBase):
    """循环节点。"""

    type: Literal[NodeType.LOOP]
    config: LoopConfig = Field(default_factory=LoopConfig)


def _variables(config: LoopConfig) -> tuple[OutputDecl, ...]:
    """名字还空着的循环变量不算。"""
    return tuple(OutputDecl(item.name, item.type) for item in config.variables if item.name)


def loop_outputs(config: LoopConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    return (*_variables(config), OutputDecl(LOOP_ITERATIONS_OUTPUT, VarType.NUMBER))


def loop_container_variables(config: LoopConfig, type_of: TypeOf) -> tuple[OutputDecl, ...]:
    return (OutputDecl(CONTAINER_INDEX, VarType.NUMBER), *_variables(config))


def loop_ref_sites(config: LoopConfig) -> tuple[RefSite, ...]:
    sites: list[RefSite] = []
    for index, item in enumerate(config.variables):
        sites.extend(value_ref_sites(f"/config/variables/{index}/initial", item.initial))
    return tuple(sites)


def loop_body_ref_sites(config: LoopConfig) -> tuple[RefSite, ...]:
    """更新在前、结束条件在后，同执行的顺序。"""
    sites: list[RefSite] = []
    for index, item in enumerate(config.updates):
        sites.extend(value_ref_sites(f"/config/updates/{index}/value", item.value))
    if config.break_condition is not None:
        sites.extend(condition_ref_sites("/config/break_condition", config.break_condition))
    return tuple(sites)


LOOP_SPEC = NodeSpec(
    type=NodeType.LOOP,
    node_model=LoopNode,
    config_model=LoopConfig,
    kinds=BOTH_KINDS,
    milestone="M2.4",
    supports_error_policy=False,
    outputs=loop_outputs,
    handles=container_handles,
    ref_sites=loop_ref_sites,
    template_sites=no_template_sites,
    container_variables=loop_container_variables,
    body_ref_sites=loop_body_ref_sites,
)
