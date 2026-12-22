"""图的规范化 JSON 和 graph_hash（docs/design/agent-v1.md 第 11.1、11.2 节）。

草稿的 draft_hash 和版本的 graph_hash 用它算，两者相等说明草稿没有未发布的修改。
先后只影响显示、不影响运行的，排好序再算：节点、连线、会话变量。
"""

from __future__ import annotations

from app.agent.dsl.graph import ConversationVariable, Edge, Graph
from app.agent.dsl.nodes import AnyNode
from app.core.utils import dumps_bytes, sha256_hex


def _node_key(node: AnyNode) -> str:
    return node.id


def _edge_key(edge: Edge) -> tuple[str, str, str]:
    return (edge.source, edge.source_handle, edge.target)


def _variable_key(variable: ConversationVariable) -> tuple[str, bytes]:
    """按名字排。名字在合法的图里唯一；草稿里重名或没起名的，再按内容排，先后照样不影响哈希。"""
    content = variable.model_dump(mode="json", exclude_defaults=True)
    return (variable.name, dumps_bytes(content, sort_keys=True))


def canonical_graph_bytes(graph: Graph) -> bytes:
    """去掉 layout；节点按 id、连线按 (source, source_handle, target)、会话变量按名字排序；
    键排序、紧凑分隔。

    等于默认值的字段不写出：没填和显式填了默认值算同一张图；
    以后给模型加带默认值的字段，已有的图的哈希也不变。
    """
    ordered = graph.model_copy(
        update={
            "nodes": sorted(graph.nodes, key=_node_key),
            "edges": sorted(graph.edges, key=_edge_key),
            "conversation_variables": sorted(graph.conversation_variables, key=_variable_key),
        }
    )
    data = ordered.model_dump(mode="json", exclude={"layout"}, exclude_defaults=True)
    return dumps_bytes(data, sort_keys=True)


def graph_hash(graph: Graph) -> str:
    """规范化 JSON 的 SHA-256，64 位小写十六进制。"""
    return sha256_hex(canonical_graph_bytes(graph))
