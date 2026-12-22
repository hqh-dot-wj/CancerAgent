"""节点用到的变量（docs/design/agent-v1.md 第 17 节「单节点试跑」）。

草稿的 GET /draft/nodes/{node_id}/refs 和调试运行校验 node_inputs 共用：

- 位置取 NODE_SPECS 的 ref_sites、template_sites，按它们在节点配置里第一次出现的顺序排
  （字段按声明的顺序、数组按下标，深度优先）；同一个模板里按占位符出现的顺序；
- 同一个变量只列一次；
- 类型和来源按这个节点能引用的变量（scope.available_variables）给；引用了不能用的变量
  （草稿还有问题）时，类型取图里声明的，来源按命名空间推，推不出的类型为 None。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from app.agent.dsl.graph import Graph
from app.agent.dsl.nodes import NODE_SPECS, AnyNode
from app.agent.dsl.scope import (
    ScopeVariable,
    VariableSource,
    VarKey,
    available_variables,
    graph_variables,
    nodes_by_id,
)
from app.agent.dsl.template import template_refs
from app.agent.dsl.types import NS_CONV, NS_START, NS_SYS, VarType
from app.agent.enums import AgentKind

__all__ = ["NodeRef", "node_ref_keys", "used_variables"]

# 命名空间本身就说明了来源的几种；其余都是节点的输出
_NAMESPACE_SOURCES: Mapping[str, VariableSource] = {
    NS_SYS: "sys",
    NS_CONV: "conv",
    NS_START: "start",
}


@dataclass(frozen=True, slots=True)
class NodeRef:
    """节点用到的一个变量。"""

    namespace: str
    name: str
    type: VarType | None
    source: VariableSource

    @property
    def key(self) -> VarKey:
        return (self.namespace, self.name)

    @property
    def dotted(self) -> str:
        """「命名空间.名字」，也是 node_inputs 的键。"""
        return f"{self.namespace}.{self.name}"


def node_ref_keys(node: AnyNode) -> tuple[VarKey, ...]:
    """节点配置里用到的变量，按第一次出现的顺序，去重。"""
    spec = NODE_SPECS[node.type]
    found: list[tuple[str, VarKey]] = [
        (site.path, site.ref.ref) for site in spec.ref_sites(node.config)
    ]
    for template in spec.template_sites(node.config):
        found.extend((template.path, key) for key in template_refs(template.text))
    order = _path_order(node.model_dump(mode="json"))
    # 稳定排序：同一个位置（一个模板）里的引用保持占位符的顺序
    found.sort(key=lambda item: order.get(item[0], len(order)))
    return tuple(dict.fromkeys(key for _path, key in found))


def used_variables(graph: Graph, kind: AgentKind, node_id: str) -> tuple[NodeRef, ...]:
    """node_id 这个节点用到的变量，带类型和来源；node_id 不在图里时抛 KeyError。"""
    node = nodes_by_id(graph)[node_id]
    visible = _index(available_variables(graph, kind, node_id))
    declared = _index(graph_variables(graph, kind))
    return tuple(_ref_of(key, visible, declared) for key in node_ref_keys(node))


def _index(variables: Iterable[ScopeVariable]) -> dict[VarKey, ScopeVariable]:
    return {variable.key: variable for variable in variables}


def _ref_of(
    key: VarKey,
    visible: Mapping[VarKey, ScopeVariable],
    declared: Mapping[VarKey, ScopeVariable],
) -> NodeRef:
    namespace, name = key
    found = visible.get(key)
    if found is not None:
        return NodeRef(namespace, name, found.type, found.source)
    known = declared.get(key)
    source = _NAMESPACE_SOURCES.get(namespace, "node")
    return NodeRef(namespace, name, None if known is None else known.type, source)


def _path_order(root: Any) -> dict[str, int]:
    """JSON Pointer → 深度优先先序遍历里的序号；dict 按键的顺序（即字段声明的顺序）。"""
    order: dict[str, int] = {}
    stack: list[tuple[str, Any]] = [("", root)]
    while stack:
        path, value = stack.pop()
        order[path] = len(order)
        stack.extend(reversed(_children(path, value)))
    return order


def _children(path: str, value: Any) -> list[tuple[str, Any]]:
    if isinstance(value, dict):
        return [(f"{path}/{_escape(str(key))}", item) for key, item in value.items()]
    if isinstance(value, list):
        return [(f"{path}/{index}", item) for index, item in enumerate(value)]
    return []


def _escape(token: str) -> str:
    """JSON Pointer 的转义（RFC 6901）：先 ~ 再 /。"""
    return token.replace("~", "~0").replace("/", "~1")
