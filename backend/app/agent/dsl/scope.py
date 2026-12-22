"""每个节点能用的变量（docs/design/agent-v1.md 第 2.5、2.8、13.2、28.1 节）。

变量选择器（M2.2 的 GET /draft/nodes/{node_id}/refs）、引用校验和单节点试跑的表单共用。
前端 dsl/scope.ts 按同一套规则推导，两边一致靠 docs/api/dsl-fixtures/ 的共用样例保证：

- 顺序固定：sys、conv（只有对话型）、start，然后按 id（码点序）列上游节点的输出和容器变量；
- 上游沿连线反向求，不看出口名，有一端不在图里的线不算；节点不是自己的上游；
- start 是命名空间：除开始节点自己以外都能用，不要求连通；
- 名字为空的声明不算；同一个命名空间里重名的只留第一个。

容器（迭代、循环，第 28.1 节「作用域」）：

- 节点所在的作用域是它的容器（container_parents），主图为 None；parent_id 指向的不是迭代、
  循环时按主图上的节点算（结构校验另报 FIELD_INVALID）。上游只沿同一作用域里的连线求；
- 容器内的节点：同一作用域里的上游，加上容器眼里的变量（容器在主图里的上游），
  容器自己的输出不在内（跑完才有）；另有一组容器变量，命名空间是容器 id，source 为 container；
- 容器的 body_ref_sites（body_variables）：容器眼里的变量、容器内的全部节点（选了失败分支的
  带上失败输出）和容器变量；
- 容器外的节点：容器内的节点永远不是它的上游，只能用容器的输出；
- graph_variables 也列出容器内节点的输出和容器变量：从容器外引用它们报 REF_NOT_UPSTREAM。

类型跟着引用走的输出（结束、迭代、聚合）和容器变量按规格的钩子推导，见 dsl/derived.py。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from app.agent.dsl.derived import NAMESPACE_IDS, DerivedTypes, VarKey, has_fail_branch
from app.agent.dsl.graph import Graph
from app.agent.dsl.node_base import CONTAINER_TYPES, FAILURE_OUTPUTS, NodeType, OutputDecl
from app.agent.dsl.nodes import NODE_SPECS, AnyNode
from app.agent.dsl.types import HANDLE_ERROR, NS_CONV, NS_START, NS_SYS, SYS_VARIABLES, VarType
from app.agent.enums import AgentKind

__all__ = [
    "GraphLinks",
    "GraphScope",
    "ScopeVariable",
    "VarKey",
    "VariableSource",
    "available_variables",
    "body_variables",
    "container_parents",
    "graph_links",
    "graph_variables",
    "has_fail_branch",
    "nodes_by_id",
    "reachable",
    "resolved_outputs",
]

VariableSource = Literal["sys", "conv", "start", "node", "container"]


@dataclass(frozen=True, slots=True)
class ScopeVariable:
    """一个能引用的变量。type 为 None：类型跟着引用走（结束、迭代、聚合的输出），又推不出来。"""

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


# 一个命名空间（节点 id 或容器 id）和它的变量；排序后拼在 sys、conv、start 之后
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


def container_parents(nodes: Mapping[str, AnyNode]) -> dict[str, str | None]:
    """节点 → 所在的容器 id，主图上的为 None（第 28.2 节）。

    parent_id 指向的不是迭代或循环（不存在、别的类型、就是自己）时按主图上的节点算：
    结构校验另报 FIELD_INVALID，免得一个错误再引出一串跨边界的连线。
    """
    return {node_id: _container_id(nodes, node) for node_id, node in nodes.items()}


def _container_id(nodes: Mapping[str, AnyNode], node: AnyNode) -> str | None:
    parent_id = node.parent_id
    if parent_id is None or parent_id == node.id:
        return None
    parent = nodes.get(parent_id)
    return parent_id if parent is not None and parent.type in CONTAINER_TYPES else None


def available_variables(graph: Graph, kind: AgentKind, node_id: str) -> tuple[ScopeVariable, ...]:
    """node_id 这个节点能引用的变量，规则见模块说明。node_id 不在图里时抛 KeyError。

    选了失败分支的上游节点，从它的 error 出口走得到的节点才多 error_code、error_message（2.8）。
    """
    return GraphScope(graph, kind).available(node_id)


def body_variables(graph: Graph, kind: AgentKind, container_id: str) -> tuple[ScopeVariable, ...]:
    """容器每轮跑完时取值的引用（body_ref_sites）能用的变量；不在图里时抛 KeyError。"""
    return GraphScope(graph, kind).body(container_id)


def graph_variables(graph: Graph, kind: AgentKind) -> tuple[ScopeVariable, ...]:
    """图里声明过的全部变量，不管在哪里引用：引用校验据此区分「不存在」和「不在上游」。

    含容器内节点的输出和容器变量；选了失败分支的节点带上 error_code、error_message。
    顺序和去重同 available_variables，同一个 id 的输出排在容器变量前面。
    """
    return GraphScope(graph, kind).declared()


def resolved_outputs(graph: Graph, kind: AgentKind, node_id: str) -> tuple[OutputDecl, ...]:
    """node_id 的输出，类型跟着引用走的已经推导好（第 28.1 节）；节点不在图里时抛 KeyError。

    不含失败分支的两个输出。io-schema 用它取任务型目标结束节点的输出类型。
    """
    scope = GraphScope(graph, kind)
    return scope.types.outputs(scope.nodes[node_id])


class GraphScope:
    """一张图的作用域。推导的类型在各节点之间共用：引用校验对每个节点各查一次，只推一遍。"""

    def __init__(self, graph: Graph, kind: AgentKind) -> None:
        self.graph = graph
        self.kind = kind
        self.nodes = nodes_by_id(graph)
        self.links = graph_links(graph)
        self.parents = container_parents(self.nodes)
        self._scoped = {
            node_id: tuple(
                source for source in sources if self.parents[source] == self.parents[node_id]
            )
            for node_id, sources in self.links.predecessors.items()
        }
        self._head = (*_SYS_SCOPE, *_conv_variables(graph, kind))
        self._start = _start_variables(self.nodes, kind)
        fixed: dict[VarKey, VarType | None] = {}
        for variable in (*self._head, *self._start):
            fixed.setdefault(variable.key, variable.type)
        self.types = DerivedTypes(self.nodes, kind, fixed)
        self._error_sides: dict[str, frozenset[str]] = {}

    def available(self, node_id: str) -> tuple[ScopeVariable, ...]:
        """node_id 这个节点能引用的变量；不在图里时抛 KeyError。"""
        if node_id not in self.nodes:
            raise KeyError(node_id)
        return self._finish(node_id, self._seen_by(node_id, frozenset()))

    def body(self, container_id: str) -> tuple[ScopeVariable, ...]:
        """容器的 body_ref_sites 能用的变量：容器眼里的、容器内的全部节点和容器变量。"""
        container = self.nodes[container_id]
        groups = self._seen_by(container_id, frozenset())
        for inner_id in self.children(container_id):
            if inner_id not in NAMESPACE_IDS:
                failure = has_fail_branch(self.nodes[inner_id])
                groups.append((inner_id, self._node_group(inner_id, failure=failure)))
        groups.append(self._container_group(container))
        return self._finish(container_id, groups)

    def declared(self) -> tuple[ScopeVariable, ...]:
        """图里声明过的全部变量，见 graph_variables。"""
        named = [node for node_id, node in self.nodes.items() if node_id not in NAMESPACE_IDS]
        groups: list[Group] = [
            (node.id, self._node_group(node.id, failure=has_fail_branch(node))) for node in named
        ]
        groups.extend(self._container_group(node) for node in named if node.type in CONTAINER_TYPES)
        return _unique([*self._head, *self._start, *_flatten(groups)])

    def children(self, container_id: str) -> list[str]:
        """直接放在这个容器里的节点，按图里的顺序。"""
        return [node_id for node_id, parent in self.parents.items() if parent == container_id]

    def descendants(self, container_id: str) -> list[str]:
        """容器里的节点，连同更深一层的（容器不能嵌套，草稿里却可能有），按图里的顺序。"""
        return [node_id for node_id in self.nodes if container_id in self._ancestors(node_id)]

    def _ancestors(self, node_id: str) -> list[str]:
        chain: list[str] = []
        parent = self.parents[node_id]
        while parent is not None and parent != node_id and parent not in chain:
            chain.append(parent)
            parent = self.parents[parent]
        return chain

    def _seen_by(self, node_id: str, visiting: frozenset[str]) -> list[Group]:
        """node_id 眼里的节点组和容器变量组（sys、conv、start 另拼）。

        同一作用域里的上游各一组；在容器里的，再加上容器眼里的各组和容器变量。
        visiting 防的是 parent_id 互相指向的草稿。
        """
        groups: list[Group] = []
        for upstream_id in self._upstream(node_id):
            failure = self._on_error_side(upstream_id, node_id)
            groups.append((upstream_id, self._node_group(upstream_id, failure=failure)))
        parent_id = self.parents[node_id]
        if parent_id is not None and parent_id not in visiting:
            groups.extend(self._seen_by(parent_id, visiting | {node_id}))
            groups.append(self._container_group(self.nodes[parent_id]))
        return groups

    def _upstream(self, node_id: str) -> list[str]:
        """同一作用域里沿连线反向走得到的节点，按图里的顺序；不含自己和命名空间。"""
        found = reachable(self._scoped[node_id], self._scoped)
        return [
            other
            for other in self.nodes
            if other in found and other != node_id and other not in NAMESPACE_IDS
        ]

    def _on_error_side(self, node_id: str, target_id: str) -> bool:
        """target_id 能不能从 node_id 的 error 出口走到：能走到才能引用它的失败输出。"""
        if not has_fail_branch(self.nodes[node_id]):
            return False
        side = self._error_sides.get(node_id)
        if side is None:
            starts = [
                edge.target
                for edge in self.graph.edges
                if edge.source == node_id and edge.source_handle == HANDLE_ERROR
            ]
            side = frozenset(reachable(starts, self.links.successors))
            self._error_sides[node_id] = side
        return target_id in side

    def _node_group(self, node_id: str, *, failure: bool) -> tuple[ScopeVariable, ...]:
        outputs = self.types.outputs(self.nodes[node_id])
        if failure:
            outputs = (*outputs, *FAILURE_OUTPUTS)
        return tuple(
            ScopeVariable(node_id, item.name, item.type, trusted=False, source="node")
            for item in outputs
        )

    def _container_group(self, container: AnyNode) -> Group:
        """容器 id 是 sys、conv、start 的（结构校验报 FIELD_INVALID）不给容器变量，同节点组。"""
        if container.id in NAMESPACE_IDS:
            return (container.id, ())
        variables = tuple(
            ScopeVariable(container.id, item.name, item.type, trusted=False, source="container")
            for item in self.types.container_variables(container)
        )
        return (container.id, variables)

    def _finish(self, node_id: str, groups: Sequence[Group]) -> tuple[ScopeVariable, ...]:
        start = self._start if node_id != NS_START else ()
        return _unique([*self._head, *start, *_flatten(groups)])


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


# ---------------------------------------------------------------- 整理


def _flatten(groups: Sequence[Group]) -> list[ScopeVariable]:
    """按 id 排；排序是稳定的，同一个 id 的几组保持加进来的先后。"""
    ordered = sorted(groups, key=lambda group: group[0])
    return [variable for _, variables in ordered for variable in variables]


def _unique(variables: Iterable[ScopeVariable]) -> tuple[ScopeVariable, ...]:
    picked: dict[VarKey, ScopeVariable] = {}
    for variable in variables:
        picked.setdefault(variable.key, variable)
    return tuple(picked.values())
