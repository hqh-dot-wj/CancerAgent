"""容器的结构规则（docs/design/agent-v1.md 第 28.2 节）：structure.py 的第 3、5、6 步用。

- parent_id 要指向迭代或循环（不能是自己），否则 FIELD_INVALID（/parent_id）；
- 容器里不能放开始、结束、回复、人工输入和另一个容器：CONTAINER_NODE_FORBIDDEN，落在里面的
  节点上，路径 /parent_id，参数 node_type；
- 连线两端所在的作用域不同，报 CONTAINER_EDGE_CROSSING，落在连线上（node_id 是源节点）。
  唯一的例外是容器的 body 连向自己里面的节点；body 连向别处也报这个；
- 可达按作用域分开算：主图从开始节点走，容器内从容器的 body 走，都只沿同一作用域里的连线；
  容器内的节点不要求走到回复或结束节点，没有出线的就是一轮的终点，出口也不报没连线。

所在的作用域取 scope.container_parents：parent_id 不合法的按主图上的节点算，免得一个
FIELD_INVALID 再引出一串跨边界的连线。
"""

from __future__ import annotations

from collections.abc import Mapping

from app.agent.dsl.graph import Edge, Graph
from app.agent.dsl.node_base import CONTAINER_FORBIDDEN_TYPES, CONTAINER_TYPES
from app.agent.dsl.nodes import AnyNode
from app.agent.dsl.scope import GraphLinks, reachable
from app.agent.dsl.types import HANDLE_BODY, START_NODE_ID
from app.agent.validation.report import Issue, IssueCode, IssueEdge, make_issue

__all__ = [
    "PARENT_PATH",
    "Parents",
    "container_issues",
    "reached",
    "round_ends",
    "scoped_links",
]

PARENT_PATH = "/parent_id"

# 节点 id → 所在的容器 id，主图上的为 None
Parents = Mapping[str, str | None]


def container_issues(graph: Graph, nodes: Mapping[str, AnyNode], parents: Parents) -> list[Issue]:
    """第 3 步：parent_id 指向的节点、容器里能放的节点、跨边界的连线，一次报全。"""
    found = [issue for node in graph.nodes for issue in _parent_issues(nodes, node)]
    found.extend(_crossing(edge) for edge in graph.edges if _crosses(parents, edge))
    return found


def _parent_issues(nodes: Mapping[str, AnyNode], node: AnyNode) -> list[Issue]:
    parent_id = node.parent_id
    if parent_id is None:
        return []
    parent = nodes.get(parent_id)
    if parent_id == node.id or parent is None or parent.type not in CONTAINER_TYPES:
        return [make_issue(IssueCode.FIELD_INVALID, node_id=node.id, path=PARENT_PATH)]
    if node.type not in CONTAINER_FORBIDDEN_TYPES:
        return []
    params = {"node_type": node.type.value}
    code = IssueCode.CONTAINER_NODE_FORBIDDEN
    return [make_issue(code, node_id=node.id, path=PARENT_PATH, params=params)]


def _crosses(parents: Parents, edge: Edge) -> bool:
    """body 只有容器有（别的节点连 body 在第 2 步报 HANDLE_UNKNOWN）。悬空的线也在第 2 步报过。"""
    if edge.source not in parents or edge.target not in parents:
        return False
    if edge.source_handle == HANDLE_BODY:
        return parents[edge.target] != edge.source
    return parents[edge.source] != parents[edge.target]


def _crossing(edge: Edge) -> Issue:
    marker = IssueEdge(source=edge.source, source_handle=edge.source_handle, target=edge.target)
    return make_issue(IssueCode.CONTAINER_EDGE_CROSSING, node_id=edge.source, edge=marker)


def scoped_links(links: GraphLinks, parents: Parents) -> GraphLinks:
    """只留两端在同一作用域里的连线：容器连向自己里面的 body 不算，跨边界的线第 3 步已经拒了。"""
    return GraphLinks(
        successors={
            node_id: tuple(other for other in targets if parents[other] == parents[node_id])
            for node_id, targets in links.successors.items()
        },
        predecessors={
            node_id: tuple(other for other in sources if parents[other] == parents[node_id])
            for node_id, sources in links.predecessors.items()
        },
    )


def _reach_starts(graph: Graph, parents: Parents) -> list[str]:
    """可达的起点：开始节点，以及各容器的 body 连向的自己里面的节点。"""
    starts: list[str] = [START_NODE_ID]
    starts.extend(
        edge.target
        for edge in graph.edges
        if edge.source_handle == HANDLE_BODY and parents.get(edge.target) == edge.source
    )
    return starts


def reached(graph: Graph, scoped: GraphLinks, parents: Parents) -> set[str]:
    """主图从开始节点、容器内从容器的 body 走得到的节点。"""
    return reachable(_reach_starts(graph, parents), scoped.successors)


def round_ends(graph: Graph, parents: Parents) -> set[str]:
    """容器内没有出线的节点：一轮在这里结束，出口不用接。"""
    sources = {edge.source for edge in graph.edges}
    return {
        node_id
        for node_id, parent in parents.items()
        if parent is not None and node_id not in sources
    }
