"""问题的排序（docs/design/agent-v1.md 第 4 节）：同一张图每次返回的问题顺序都一样。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from app.agent.dsl.graph import Graph
from app.agent.validation.report import Issue

__all__ = ["node_order", "sort_issues"]

PathKey = tuple[tuple[int, int, str], ...]


def sort_issues(graph: Graph, issues: Iterable[Issue]) -> list[Issue]:
    """整张图的问题在前，其余按节点在图里的顺序，再按路径；同一处的保持生成的顺序。

    路径按段比较，数字段按数值：/items/10 排在 /items/2 之后。
    """
    order = _node_index(graph)
    return sorted(issues, key=lambda issue: (_rank(order, issue.node_id), _path_key(issue.path)))


def node_order(graph: Graph, issues: Iterable[Issue]) -> list[Issue]:
    """只按节点排（整张图的在前），同一个节点的保持生成的顺序：资源校验合并几类问题时用。"""
    order = _node_index(graph)
    return sorted(issues, key=lambda issue: _rank(order, issue.node_id))


def _node_index(graph: Graph) -> dict[str, int]:
    order: dict[str, int] = {}
    for index, node in enumerate(graph.nodes):
        order.setdefault(node.id, index)
    return order


def _rank(order: Mapping[str, int], node_id: str | None) -> int:
    return -1 if node_id is None else order.get(node_id, -1)


def _path_key(path: str | None) -> PathKey:
    if not path:
        return ()
    return tuple(
        (0, int(part), "") if part.isascii() and part.isdigit() else (1, 0, part)
        for part in path.split("/")[1:]
    )
