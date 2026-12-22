"""整张图（docs/design/agent-v1.md 第 2.1–2.3、12.2、20 节）。

节点、连线、会话变量的数量和整张图的大小不写进 schema，只导出常量：
超了由保存草稿的服务返回 400 GRAPH_INVALID，而不是请求校验的 422。
"""

from __future__ import annotations

from pydantic import Field

from app.agent.dsl.nodes import AnyNode
from app.agent.dsl.types import (
    HANDLE_BODY,
    HANDLE_ELSE,
    HANDLE_ERROR,
    HANDLE_OUT,
    HANDLE_TIMEOUT,
    RESERVED_HANDLES,
    ConstValue,
    DslModel,
    HandleName,
    NodeId,
    VarName,
    VarType,
)
from app.agent.enums import AgentKind
from app.core.config import RUNTIME_GRAPH_LIMIT_FACTOR

__all__ = [
    "DSL_VERSION",
    "HANDLE_BODY",
    "HANDLE_ELSE",
    "HANDLE_ERROR",
    "HANDLE_OUT",
    "HANDLE_TIMEOUT",
    "LIMIT_MAX_FACTOR",
    "MAX_CONVERSATION_VARIABLES",
    "MAX_EDGES",
    "MAX_GRAPH_BYTES",
    "MAX_NODES",
    "RESERVED_HANDLES",
    "ConversationVariable",
    "Edge",
    "Graph",
    "GraphLimits",
    "LimitBound",
    "LimitBounds",
    "NodePosition",
    "limit_bounds",
]

DSL_VERSION = 1
MAX_NODES = 200  # 容器内部的节点也算
MAX_EDGES = 400
MAX_CONVERSATION_VARIABLES = 20
MAX_GRAPH_BYTES = 1024 * 1024
# 图上的 limits 最多能调到平台默认值的几倍（第 20 节）；数值只在配置模块里定义一处
LIMIT_MAX_FACTOR = RUNTIME_GRAPH_LIMIT_FACTOR


class Edge(DslModel):
    """连线。没有 id；同一组 (source, source_handle, target) 只能出现一次。"""

    source: NodeId
    source_handle: HandleName = HANDLE_OUT
    target: NodeId


class NodePosition(DslModel):
    """节点在画布上的位置。容器节点另有宽高，容器内节点的坐标相对容器。"""

    x: float
    y: float
    width: float | None = None
    height: float | None = None


class GraphLimits(DslModel):
    """整次运行的上限，不填的项用平台默认值；可调范围见草稿接口的 limit_bounds。"""

    max_node_executions: int | None = None
    timeout_seconds: int | None = Field(default=None, description="不含暂停等待的时间")
    max_run_tokens: int | None = None


class ConversationVariable(DslModel):
    """会话变量：只有对话型能声明，跨轮保留。default 不填时初值为 null。"""

    name: VarName = ""
    type: VarType = VarType.STRING
    default: ConstValue | None = None


class Graph(DslModel):
    """智能体的图（DSL v1）。"""

    dsl_version: int = Field(ge=1, description="不认识的版本由服务返回 400")
    kind: AgentKind
    conversation_variables: list[ConversationVariable] = Field(default_factory=list)
    nodes: list[AnyNode] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    limits: GraphLimits = Field(default_factory=GraphLimits)
    layout: dict[str, NodePosition] = Field(
        default_factory=dict, description="键是节点 id；和执行无关，比较版本时忽略"
    )


class LimitBound(DslModel):
    """图上 limits 的一项：平台默认值，以及最多能调到多少。"""

    default: int
    max: int


class LimitBounds(DslModel):
    """图上 limits 每一项的可调范围，按智能体的类型取平台配置。"""

    max_node_executions: LimitBound
    timeout_seconds: LimitBound
    max_run_tokens: LimitBound


def _bound(default: int) -> LimitBound:
    return LimitBound(default=default, max=default * LIMIT_MAX_FACTOR)


def limit_bounds(
    *, max_node_executions: int, timeout_seconds: int, max_run_tokens: int
) -> LimitBounds:
    """传入平台对这种智能体的默认值，最大值是默认值的 LIMIT_MAX_FACTOR 倍。"""
    return LimitBounds(
        max_node_executions=_bound(max_node_executions),
        timeout_seconds=_bound(timeout_seconds),
        max_run_tokens=_bound(max_run_tokens),
    )
