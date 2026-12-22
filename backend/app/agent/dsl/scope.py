"""每个节点能用的变量（docs/design/agent-v1.md 第 2.5、2.8、13.2 节）。

变量选择器（M2.2 的 GET /draft/nodes/{node_id}/refs）、引用校验和单节点试跑的表单共用。
前端 dsl/scope.ts 按同一套规则推导，两边一致靠 docs/api/dsl-fixtures/ 的共用样例保证：

- 顺序固定：sys、conv（只有对话型）、start，然后按节点 id（码点序）列上游节点的输出；
- 上游沿连线反向求，不看出口名，有一端不在图里的线不算；节点不是自己的上游；
- start 是命名空间：除开始节点自己以外都能用，不要求连通；
- 名字为空的声明不算；同一个命名空间里重名的只留第一个。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from app.agent.dsl.graph import Graph
from app.agent.dsl.node_base import FAILURE_OUTPUTS, NodeType, OutputDecl
from app.agent.dsl.nodes import NODE_SPECS, AnyNode, EndNode
from app.agent.dsl.types import (
    HANDLE_ERROR,
    NS_CONV,
    NS_START,
    NS_SYS,
    RESERVED_NODE_IDS,
    SYS_VARIABLES,
    VarType,
)
from app.agent.enums import AgentKind

__all__ = [
    "GraphLinks",
    "ScopeVariable",
    "VariableSource",
    "available_variables",
    "graph_links",
    "graph_variables",
    "nodes_by_id",
    "reachable",
]

VariableSource = Literal["sys", "conv", "start", "node", "container"]
VarKey = tuple[str, str]

# 这些 id 是变量的命名空间。普通节点用了它们（结构校验报 FIELD_INVALID）也不进作用域，
# 免得和 sys、conv、start 混在一起
_NAMESPACE_IDS = RESERVED_NODE_IDS | {NS_START}


@dataclass(frozen=True, slots=True)
class ScopeVariable:
    """一个能引用的变量。type 为 None：结束节点的输出「同所引用的变量」，又推不出来。"""

    namespace: str
    name: str
    type: VarType | None
    trusted: bool  # 只有 sys 可信（第 2.5 节）
    source: VariableSource

    @property
    def key(self) -> VarKey:
        return (self.namespace, self.name)

    @property
    def dotted(self) -> str:
        """问题参数里的写法，如 agent.text。"""
        return f"{self.namespace}.{self.name}"


# 一个命名空间（节点 id）和它的变量；排序后拼在 sys、conv、start 之后
Group = tuple[str, tuple[ScopeVariable, ...]]


@dataclass(frozen=True, slots=True)
class GraphLinks:
    """按节点 id 的邻接表：两端都在图里的线才算，不看出口名；同一对节点之间的多条线算一条。"""

    successors: Mapping[str, tuple[str, ...]]
    predecessors: Mapping[str, tuple[str, ...]]


_SYS_SCOPE = tuple(
    ScopeVariable(NS_SYS, name, var_type, trusted=True, source="sys")
    for name, var_type in SYS_VARIABLES.items()
)


def nodes_by_id(graph: Graph) -> dict[str, AnyNode]:
    """id → 节点，按图里的顺序。保存草稿时已拒绝重复的 id；万一重复，留第一个。"""
    found: dict[str, AnyNode] = {}
    for node in graph.nodes:
        found.setdefault(node.id, node)
    return found


def graph_links(graph: Graph) -> GraphLinks:
    """连线的邻接表，键按节点在图里的顺序。"""
    ids = nodes_by_id(graph)
    successors: dict[str, dict[str, None]] = {node_id: {} for node_id in ids}
    predecessors: dict[str, dict[str, None]] = {node_id: {} for node_id in ids}
    for edge in graph.edges:
        if edge.source in ids and edge.target in ids:
            successors[edge.source][edge.target] = None
            predecessors[edge.target][edge.source] = None
    return GraphLinks(
        successors={node_id: tuple(targets) for node_id, targets in successors.items()},
        predecessors={node_id: tuple(sources) for node_id, sources in predecessors.items()},
    )


def reachable(starts: Iterable[str], neighbors: Mapping[str, tuple[str, ...]]) -> set[str]:
    """从 starts 沿 neighbors 走得到的节点，包括 starts 自己。"""
    seen = set(starts)
    queue = deque(seen)
    while queue:
        for neighbor in neighbors.get(queue.popleft(), ()):
            if neighbor not in seen:
                seen.add(neighbor)
                queue.append(neighbor)
    return seen


def available_variables(graph: Graph, kind: AgentKind, node_id: str) -> tuple[ScopeVariable, ...]:
    """node_id 这个节点能引用的变量，规则见模块说明。node_id 不在图里时抛 KeyError。

    选了失败分支的上游节点，从它的 error 出口走得到的节点才多 error_code、error_message（2.8）。
    """
    nodes = nodes_by_id(graph)
    target = nodes[node_id]
    links = graph_links(graph)
    known = _declared_types(graph, kind, nodes)
    upstream = reachable(links.predecessors[node_id], links.predecessors) - {node_id}
    groups: list[Group] = []
    for upstream_id in upstream - _NAMESPACE_IDS:
        node = nodes[upstream_id]
        failure = _on_error_side(graph, node, node_id, links)
        groups.append((upstream_id, _node_variables(node, kind, known, with_failure=failure)))
    groups.extend(_container_groups(graph, target))
    head = [*_SYS_SCOPE, *_conv_variables(graph, kind)]
    if node_id != NS_START:
        head.extend(_start_variables(nodes, kind))
    return _unique([*head, *_flatten(groups)])


def graph_variables(graph: Graph, kind: AgentKind) -> tuple[ScopeVariable, ...]:
    """图里声明过的全部变量，不管在哪里引用：引用校验据此区分「不存在」和「不在上游」。

    选了失败分支的节点带上 error_code、error_message；顺序和去重同 available_variables。
    """
    nodes = nodes_by_id(graph)
    known = _declared_types(graph, kind, nodes)
    groups: list[Group] = [
        (node_id, _node_variables(node, kind, known, with_failure=_has_fail_branch(node)))
        for node_id, node in nodes.items()
        if node_id not in _NAMESPACE_IDS
    ]
    head = [*_SYS_SCOPE, *_conv_variables(graph, kind), *_start_variables(nodes, kind)]
    return _unique([*head, *_flatten(groups)])


# ---------------------------------------------------------------- 各组变量


def _conv_variables(graph: Graph, kind: AgentKind) -> tuple[ScopeVariable, ...]:
    if kind != AgentKind.CHAT:
        return ()
    return tuple(
        ScopeVariable(NS_CONV, item.name, item.type, trusted=False, source="conv")
        for item in graph.conversation_variables
        if item.name
    )


def _start_variables(nodes: Mapping[str, AnyNode], kind: AgentKind) -> tuple[ScopeVariable, ...]:
    start = nodes.get(NS_START)
    if start is None or start.type != NodeType.START:
        return ()
    outputs = NODE_SPECS[NodeType.START].outputs(start.config, kind)
    return tuple(
        ScopeVariable(NS_START, item.name, item.type, trusted=False, source="start")
        for item in outputs
    )


def _node_variables(
    node: AnyNode,
    kind: AgentKind,
    known: Mapping[VarKey, VarType | None],
    *,
    with_failure: bool,
) -> tuple[ScopeVariable, ...]:
    outputs = _declared_outputs(node, kind, known)
    if with_failure:
        outputs = (*outputs, *FAILURE_OUTPUTS)
    return tuple(
        ScopeVariable(node.id, item.name, item.type, trusted=False, source="node")
        for item in outputs
    )


def _declared_outputs(
    node: AnyNode, kind: AgentKind, known: Mapping[VarKey, VarType | None]
) -> tuple[OutputDecl, ...]:
    """节点的输出声明。结束节点的类型同所引用的变量，按图里声明的类型补上，推不出来为 None。"""
    if not isinstance(node, EndNode):
        return NODE_SPECS[node.type].outputs(node.config, kind)
    # 名字为空的不算输出，同 nodes/end.py 的 end_outputs
    return tuple(
        OutputDecl(item.name, None if item.value is None else known.get(item.value.ref))
        for item in node.config.outputs
        if item.name
    )


def _declared_types(
    graph: Graph, kind: AgentKind, nodes: Mapping[str, AnyNode]
) -> dict[VarKey, VarType | None]:
    """结束节点以外声明过的变量的类型。结束节点没有出口，不会被另一个结束节点引用。"""
    variables = [*_SYS_SCOPE, *_conv_variables(graph, kind), *_start_variables(nodes, kind)]
    for node_id, node in nodes.items():
        if node_id in _NAMESPACE_IDS or isinstance(node, EndNode):
            continue
        variables.extend(_node_variables(node, kind, {}, with_failure=False))
    types: dict[VarKey, VarType | None] = {}
    for variable in variables:
        types.setdefault(variable.key, variable.type)
    return types


def _container_groups(graph: Graph, node: AnyNode) -> list[Group]:
    """容器给内部节点的变量：迭代的 item、index，循环的 index 和循环变量，source 为 container。

    M2.1 没有容器。M2.4 在这里按 node.parent_id 给出，同时把容器的上游并入内部节点的上游、
    把容器内部的节点从容器外的上游里去掉（第 13.2 节）。
    """
    return []


# ---------------------------------------------------------------- 失败分支


def _has_fail_branch(node: AnyNode) -> bool:
    policy = node.error_policy
    supported = NODE_SPECS[node.type].supports_error_policy
    return supported and policy is not None and policy.on_error == "fail_branch"


def _on_error_side(graph: Graph, node: AnyNode, target_id: str, links: GraphLinks) -> bool:
    """target_id 能不能从 node 的 error 出口走到：能走到才能引用它的 error_code、error_message。"""
    if not _has_fail_branch(node):
        return False
    starts = [
        edge.target
        for edge in graph.edges
        if edge.source == node.id and edge.source_handle == HANDLE_ERROR
    ]
    return target_id in reachable(starts, links.successors)


# ---------------------------------------------------------------- 整理


def _flatten(groups: Sequence[Group]) -> list[ScopeVariable]:
    ordered = sorted(groups, key=lambda group: group[0])
    return [variable for _, variables in ordered for variable in variables]


def _unique(variables: Iterable[ScopeVariable]) -> tuple[ScopeVariable, ...]:
    picked: dict[VarKey, ScopeVariable] = {}
    for variable in variables:
        picked.setdefault(variable.key, variable)
    return tuple(picked.values())
