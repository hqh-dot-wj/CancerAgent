"""工具节点（docs/design/agent-v1.md 第 3.3 节；toolhub-v1.md 第 7、8 节）。

调一个绑定里的一项操作，参数由搭建者配好（常量或引用）。输出固定有 text、json；
操作声明了输出结构时，顶层字段各出一个输出。输出结构是 toolhub 里的外部数据，
所以选操作时由画布按已复核的 output_schema 算出 output_fields 存进配置（规则见 tool_outputs.py），
节点规格只看配置；发布校验再按当前的已复核定义核对，对不上报 TOOL_OUTPUTS_CHANGED。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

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
from app.agent.dsl.types import DslModel, ResourceId, ValueOrRef, VarName, VarType
from app.agent.enums import AgentKind

# 操作名、参数名、结构化内容里的字段名，同 MCP 的 tool name 上限（toolhub-v1.md 2.2）
OPERATION_NAME_MAX_LENGTH = 128
TOOL_ARGUMENTS_MAX = 64
TOOL_OUTPUT_FIELDS_MAX = 64
# 节点自己的超时：不填用工具的上限；填了也不能超过它（发布校验按 describe_bindings 查）
TOOL_TIMEOUT_MIN_MS = 1000
TOOL_TIMEOUT_MAX_MS = 300000

TOOL_TEXT_OUTPUT = "text"
TOOL_JSON_OUTPUT = "json"
TOOL_BASE_OUTPUTS = (
    OutputDecl(TOOL_TEXT_OUTPUT, VarType.STRING),
    OutputDecl(TOOL_JSON_OUTPUT, VarType.OBJECT),
)
TOOL_RESERVED_OUTPUT_NAMES = frozenset({TOOL_TEXT_OUTPUT, TOOL_JSON_OUTPUT})
# 结构化内容的根不是对象时包成 {"value": …}（toolhub-v1.md 4.4）
TOOL_WRAPPED_VALUE_KEY = "value"

type OperationName = Annotated[str, StringConstraints(max_length=OPERATION_NAME_MAX_LENGTH)]


class ToolOutputField(DslModel):
    """操作输出结构的一个顶层字段。name 是节点的输出名，key 是结构化内容里的原名。"""

    name: VarName
    key: OperationName
    type: VarType


class ToolConfig(DslModel):
    """工具节点的配置。参数名是操作输入结构的顶层属性名，必填和类型由发布校验按 input_schema 查。"""

    binding_id: ResourceId = Field(default="", description="这个智能体上的一个工具绑定（bind_…）")
    operation: OperationName = Field(default="", description="绑定里启用的一项操作")
    arguments: dict[OperationName, ValueOrRef] = Field(
        default_factory=dict, max_length=TOOL_ARGUMENTS_MAX, description="{参数名: 常量或引用}"
    )
    timeout_ms: int | None = Field(
        default=None,
        ge=TOOL_TIMEOUT_MIN_MS,
        le=TOOL_TIMEOUT_MAX_MS,
        description="不填用工具的上限，填了不能超过它",
    )
    output_fields: list[ToolOutputField] = Field(
        default_factory=list,
        max_length=TOOL_OUTPUT_FIELDS_MAX,
        description="选操作时按已复核的 output_schema 算出；规则见 docs/api/dsl-fixtures 的样例",
    )


class ToolNode(NodeBase):
    """工具节点。"""

    type: Literal[NodeType.TOOL]
    config: ToolConfig = Field(default_factory=ToolConfig)


def tool_outputs(config: ToolConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    """text、json，加输出结构的顶层字段；名字和保留名重了的不算（output_fields 本来不会这样）。"""
    extra = tuple(
        OutputDecl(item.name, item.type)
        for item in config.output_fields
        if item.name and item.name not in TOOL_RESERVED_OUTPUT_NAMES
    )
    return (*TOOL_BASE_OUTPUTS, *extra)


def argument_path(name: str) -> str:
    """参数在节点里的 JSON Pointer：参数名可能带 / 和 ~，按 RFC 6901 转义。"""
    escaped = name.replace("~", "~0").replace("/", "~1")
    return f"/config/arguments/{escaped}"


def tool_ref_sites(config: ToolConfig) -> tuple[RefSite, ...]:
    sites: list[RefSite] = []
    for name, value in config.arguments.items():
        sites.extend(value_ref_sites(argument_path(name), value))
    return tuple(sites)


TOOL_SPEC = NodeSpec(
    type=NodeType.TOOL,
    node_model=ToolNode,
    config_model=ToolConfig,
    kinds=BOTH_KINDS,
    milestone="M2.3",
    supports_error_policy=True,
    outputs=tool_outputs,
    handles=out_handle,
    ref_sites=tool_ref_sites,
    template_sites=no_template_sites,
)
