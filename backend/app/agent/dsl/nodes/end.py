"""结束节点（docs/design/agent-v1.md 第 3.2 节）：只有任务型能用，恰好一个，没有出口。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    TASK_ONLY,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    RefSite,
    TypeOf,
    no_handles,
    no_template_sites,
    value_ref_sites,
)
from app.agent.dsl.types import DslModel, Ref, VarName
from app.agent.enums import AgentKind

END_OUTPUTS_MAX = 20


class EndOutput(DslModel):
    """一项输出：value 只能是引用，输出的类型就是引用的类型。"""

    name: VarName = ""
    value: Ref | None = None


class EndConfig(DslModel):
    """结束节点的配置。被当作工具或子流程调用时，输出的 JSON Schema 由它生成。"""

    outputs: list[EndOutput] = Field(default_factory=list, max_length=END_OUTPUTS_MAX)


class EndNode(NodeBase):
    """结束节点。"""

    type: Literal[NodeType.END]
    config: EndConfig = Field(default_factory=EndConfig)


def end_outputs(config: EndConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    """类型同所引用的变量，记作 None。名字还空着的不算输出。"""
    return tuple(OutputDecl(item.name, None) for item in config.outputs if item.name)


def end_derived_outputs(config: EndConfig, type_of: TypeOf) -> tuple[OutputDecl, ...]:
    """类型同所引用的变量；还没选引用的推不出来。"""
    return tuple(
        OutputDecl(item.name, None if item.value is None else type_of(item.value))
        for item in config.outputs
        if item.name
    )


def end_ref_sites(config: EndConfig) -> tuple[RefSite, ...]:
    sites: list[RefSite] = []
    for index, item in enumerate(config.outputs):
        sites.extend(value_ref_sites(f"/config/outputs/{index}/value", item.value))
    return tuple(sites)


END_SPEC = NodeSpec(
    type=NodeType.END,
    node_model=EndNode,
    config_model=EndConfig,
    kinds=TASK_ONLY,
    milestone="M2.1",
    supports_error_policy=False,
    outputs=end_outputs,
    handles=no_handles,
    ref_sites=end_ref_sites,
    template_sites=no_template_sites,
    derived_outputs=end_derived_outputs,
)
