"""子流程节点（docs/design/agent-v1.md 第 3.4、28.1、28.4、28.5 节）。

调另一个已发布的智能体，等它跑完。和工具节点一样，输出写在配置里（output_fields），
快照自己说得清输出：画布选目标、点「刷新」时按 GET /agents/{id}/io-schema 填；
发布校验按目标的当前版本核对，对不上报 SUBFLOW_OUTPUTS_CHANGED。

- 任务型目标：inputs 按它开始节点的 inputs，输出是它结束节点的 outputs；
- 对话型目标：inputs 只有 query（string，必填），输出固定是 text；
- 目标的版本在发布时锁定，存进快照的 subflows（调用点就是节点 id）。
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
    no_template_sites,
    out_handle,
    value_ref_sites,
)
from app.agent.dsl.nodes.end import END_OUTPUTS_MAX
from app.agent.dsl.nodes.start import START_INPUTS_MAX
from app.agent.dsl.types import DslModel, ResourceId, ValueOrRef, VarName, VarType
from app.agent.enums import AgentKind

SUBFLOW_INPUTS_MAX = START_INPUTS_MAX
SUBFLOW_OUTPUTS_MAX = END_OUTPUTS_MAX
# 对话型目标只有一个输入、一个输出
SUBFLOW_QUERY_INPUT = "query"
SUBFLOW_TEXT_OUTPUT = "text"


class SubflowOutputField(DslModel):
    """目标的一个输出：名字和类型都照目标当前版本的 io-schema。"""

    name: VarName
    type: VarType


class SubflowConfig(DslModel):
    """子流程节点的配置。agent_id 发布前要选，缺了报 FIELD_REQUIRED。"""

    agent_id: ResourceId = Field(default="", description="目标智能体的 ID")
    inputs: dict[VarName, ValueOrRef] = Field(
        default_factory=dict, max_length=SUBFLOW_INPUTS_MAX, description="{输入名: 常量或引用}"
    )
    output_fields: list[SubflowOutputField] = Field(
        default_factory=list,
        max_length=SUBFLOW_OUTPUTS_MAX,
        description="选目标时按它当前版本的 io-schema 填",
    )


class SubflowNode(NodeBase):
    """子流程节点。"""

    type: Literal[NodeType.SUBFLOW]
    config: SubflowConfig = Field(default_factory=SubflowConfig)


def subflow_outputs(config: SubflowConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    return tuple(OutputDecl(item.name, item.type) for item in config.output_fields if item.name)


def input_path(name: str) -> str:
    """输入在节点里的 JSON Pointer：名字可能带 / 和 ~，按 RFC 6901 转义。"""
    escaped = name.replace("~", "~0").replace("/", "~1")
    return f"/config/inputs/{escaped}"


def subflow_ref_sites(config: SubflowConfig) -> tuple[RefSite, ...]:
    sites: list[RefSite] = []
    for name, value in config.inputs.items():
        sites.extend(value_ref_sites(input_path(name), value))
    return tuple(sites)


SUBFLOW_SPEC = NodeSpec(
    type=NodeType.SUBFLOW,
    node_model=SubflowNode,
    config_model=SubflowConfig,
    kinds=BOTH_KINDS,
    milestone="M2.4",
    supports_error_policy=True,
    outputs=subflow_outputs,
    handles=out_handle,
    ref_sites=subflow_ref_sites,
    template_sites=no_template_sites,
)
