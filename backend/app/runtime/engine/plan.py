"""执行计划（docs/design/agent-v1.md 第 14.2、14.6 节）：把快照里的图编译成调度用的结构。

- 每个节点一个 PlannedNode：出口用 node_handles，输出声明用 NODE_SPECS[type].outputs；
- 连线按顺序编号，按节点记出线和入线，调度器按编号记每条线的状态（未定、通、断）；
- 层次是从开始节点算起的最长路径：多个回复节点按（层次，节点 id）的顺序输出；
- 回复节点的模板在这里切段（第 14.6 节第 1 步）：找出能流式转发的直接上游 S（智能体、大模型或
  技能，只有 out 一个出口），在模板里第一个 S.text 处切成前后两段；
- scope 是容器作用域：主图为 None，只收 parent_id 为空的节点；迭代、循环的内部子图按容器 id
  各编一份（M2.4，第 28.5 节），编主图时一起编好放进 bodies，主图的计划里没有容器内的节点。
  跨作用域的连线（容器的 body 出口）两份都不进，所以内部计划的起点就是没有内部入线的节点，
  也就是 body 连向的节点；
- 单节点试跑（第 17 节）的计划里只有选中的节点、没有连线，partial 为真：不要求走到结束节点，
  选中的出口不再往下走。试的是容器时连同内部一起试，bodies 里照样有它的内部计划。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from app.agent.dsl import (
    CONTAINER_TYPES,
    HANDLE_OUT,
    NODE_SPECS,
    AnswerNode,
    AnyNode,
    ConversationVariable,
    Graph,
    NodeBase,
    NodeType,
    node_handles,
)
from app.agent.dsl.template import RefSegment
from app.agent.enums import AgentKind
from app.runtime.engine.context import PlannedNode
from app.runtime.engine.render import Segment, segments_text, template_refs, template_segments

__all__ = [
    "STREAM_OUTPUT",
    "STREAM_SOURCE_TYPES",
    "ExecutionPlan",
    "PlanError",
    "PlannedEdge",
    "StreamSplit",
    "body_refs",
    "compile_plan",
    "node_of",
    "node_refs",
    "outer_refs",
    "plan_node",
    "single_node_plan",
]

# 文本增量能被回复节点流式转发的节点类型，转发的是它们的 text 输出（第 14.6 节）
STREAM_SOURCE_TYPES = frozenset({NodeType.AGENT, NodeType.LLM, NodeType.SKILL})
STREAM_OUTPUT = "text"

VarKey = tuple[str, str]
type _Endpoint = Callable[[PlannedEdge], str]


class PlanError(ValueError):
    """图不能执行：有环，或试跑的节点不在图里。到这里说明快照被改坏了。"""


@dataclass(frozen=True, slots=True)
class PlannedEdge:
    source: str
    handle: str
    target: str


@dataclass(frozen=True, slots=True)
class StreamSplit:
    """回复节点在 S.text 处切开的两段模板；prefix_refs 是前一段引用的变量。"""

    prefix: str
    suffix: str
    prefix_refs: tuple[VarKey, ...]


@dataclass(frozen=True, slots=True)
class ExecutionPlan:
    kind: AgentKind
    scope: str | None
    nodes: Mapping[str, PlannedNode]
    edges: tuple[PlannedEdge, ...]
    outgoing: Mapping[str, tuple[int, ...]]
    incoming: Mapping[str, tuple[int, ...]]
    layers: Mapping[str, int]
    # 回复节点按输出顺序排好
    answers: tuple[str, ...]
    # 回复节点 → 能流式转发的上游 S → 切开的模板
    streams: Mapping[str, Mapping[str, StreamSplit]]
    # 节点用到的变量：步骤的 input 按它从变量池取值
    inputs: Mapping[str, tuple[VarKey, ...]]
    conversation: tuple[ConversationVariable, ...]
    end_id: str | None
    # 单节点试跑：只有一个节点，不要求走到结束节点，回答只在试的是回复节点时有
    partial: bool = False
    # 容器 id → 内部的执行计划（scope 为容器 id）；只有主图的计划有
    bodies: Mapping[str, ExecutionPlan] = field(default_factory=lambda: MappingProxyType({}))

    def rank(self, node_id: str) -> tuple[int, str]:
        """就绪队列和输出顺序都按（层次，节点 id）排。"""
        return (self.layers[node_id], node_id)

    def targets(self, node_id: str) -> tuple[str, ...]:
        return tuple(self.edges[index].target for index in self.outgoing[node_id])

    def stream_sources(self) -> frozenset[str]:
        """有回复节点可能流式转发它的 text 的节点。"""
        return frozenset(source for splits in self.streams.values() for source in splits)


def plan_node(node: AnyNode, kind: AgentKind) -> PlannedNode:
    """把 DSL 节点包成执行计划里的节点（和 tests/helpers/runtime_fakes.planned 一致）。"""
    spec = NODE_SPECS[node.type]
    return PlannedNode(
        id=node.id,
        type=node.type,
        node=node,
        handles=tuple(node_handles(node)),
        outputs=tuple(spec.outputs(node.config, kind)),
        parent_id=node.parent_id,
    )


def node_of[N: NodeBase](planned: PlannedNode, node_class: type[N]) -> N:
    """执行器取自己那种节点的模型；注册表配错了才会类型不符。"""
    node = planned.node
    if not isinstance(node, node_class):
        raise TypeError(f"节点 {planned.id} 不是 {node_class.__name__}")
    return node


def node_refs(node: AnyNode) -> tuple[VarKey, ...]:
    """节点配置里用到的全部变量：取值的引用，加上模板里的占位符。"""
    spec = NODE_SPECS[node.type]
    found = [(site.ref.namespace, site.ref.name) for site in spec.ref_sites(node.config)]
    for site in spec.template_sites(node.config):
        found.extend(template_refs(site.text))
    return tuple(dict.fromkeys(found))


def body_refs(node: AnyNode) -> tuple[VarKey, ...]:
    """容器每轮跑完时在容器里取值的引用（规格的 body_ref_sites），按配置里的先后去重。

    迭代是 output；循环是各 updates 的 value，再是 break_condition 里的引用。不是容器的节点为空。
    """
    sites = NODE_SPECS[node.type].body_ref_sites
    if sites is None:
        return ()
    return tuple(dict.fromkeys((site.ref.namespace, site.ref.name) for site in sites(node.config)))


def outer_refs(plan: ExecutionPlan, node_id: str) -> tuple[VarKey, ...]:
    """节点要从它的作用域外面取的变量：单节点试跑按它往变量池里填 node_inputs。

    普通节点就是它用到的变量；容器再加上内部各节点用到的、每轮取值的引用，去掉容器内的节点
    和容器变量（这一轮里才有）。
    """
    body = plan.bodies.get(node_id)
    if body is None:
        return plan.inputs.get(node_id, ())
    found = [*plan.inputs.get(node_id, ())]
    for refs in body.inputs.values():
        found.extend(refs)
    found.extend(body_refs(plan.nodes[node_id].node))
    inside = {node_id, *body.nodes}
    return tuple(dict.fromkeys(key for key in found if key[0] not in inside))


def compile_plan(graph: Graph, *, scope: str | None = None) -> ExecutionPlan:
    """scope 为 None 编主图，容器的内部计划一起编进 bodies；给了容器 id 只编这个容器的内部。"""
    nodes = {
        node.id: plan_node(node, graph.kind) for node in graph.nodes if node.parent_id == scope
    }
    edges = tuple(
        PlannedEdge(edge.source, edge.source_handle, edge.target)
        for edge in graph.edges
        if edge.source in nodes and edge.target in nodes
    )
    outgoing = _index_edges(nodes, edges, lambda edge: edge.source)
    incoming = _index_edges(nodes, edges, lambda edge: edge.target)
    layers = _layers(nodes, edges, outgoing, incoming)
    answers = tuple(
        sorted(
            (node_id for node_id, node in nodes.items() if node.type == NodeType.ANSWER),
            key=lambda node_id: (layers[node_id], node_id),
        )
    )
    streams = {
        answer_id: MappingProxyType(_stream_splits(nodes, edges, incoming, answer_id))
        for answer_id in answers
    }
    end_ids = [node_id for node_id, node in nodes.items() if node.type == NodeType.END]
    return ExecutionPlan(
        kind=graph.kind,
        scope=scope,
        nodes=MappingProxyType(nodes),
        edges=edges,
        outgoing=MappingProxyType(outgoing),
        incoming=MappingProxyType(incoming),
        layers=MappingProxyType(layers),
        answers=answers,
        streams=MappingProxyType(streams),
        inputs=MappingProxyType({node_id: node_refs(node.node) for node_id, node in nodes.items()}),
        conversation=tuple(graph.conversation_variables) if scope is None else (),
        end_id=end_ids[0] if end_ids else None,
        bodies=MappingProxyType(_bodies(graph, nodes) if scope is None else {}),
    )


def _bodies(graph: Graph, nodes: Mapping[str, PlannedNode]) -> dict[str, ExecutionPlan]:
    """主图里每个容器的内部计划；容器不能嵌套，内部计划里没有容器。"""
    return {
        node_id: compile_plan(graph, scope=node_id)
        for node_id, node in nodes.items()
        if node.type in CONTAINER_TYPES
    }


def single_node_plan(graph: Graph, node_id: str) -> ExecutionPlan:
    """只有这一个节点、没有连线的计划，会话变量的声明照常带上；节点不在图里抛 PlanError。

    试的是容器时连同内部一起试：主图只有容器，内部的节点和连线编进 bodies。
    """
    nodes = [node for node in graph.nodes if node.id == node_id and node.parent_id is None]
    if not nodes:
        raise PlanError(f"节点 {node_id} 不在图里")
    inner = [node for node in graph.nodes if node.parent_id == node_id]
    kept = {node.id for node in inner}
    edges = [edge for edge in graph.edges if edge.source in kept and edge.target in kept]
    alone = graph.model_copy(update={"nodes": [nodes[0], *inner], "edges": edges})
    return replace(compile_plan(alone), partial=True)


def _index_edges(
    nodes: Mapping[str, PlannedNode],
    edges: Sequence[PlannedEdge],
    endpoint: _Endpoint,
) -> dict[str, tuple[int, ...]]:
    found: dict[str, list[int]] = {node_id: [] for node_id in nodes}
    for index, edge in enumerate(edges):
        found[endpoint(edge)].append(index)
    return {node_id: tuple(indexes) for node_id, indexes in found.items()}


def _layers(
    nodes: Mapping[str, PlannedNode],
    edges: Sequence[PlannedEdge],
    outgoing: Mapping[str, tuple[int, ...]],
    incoming: Mapping[str, tuple[int, ...]],
) -> dict[str, int]:
    """Kahn 算法：入度为 0 的在第 0 层，其余是上游最大层次加 1；有节点排不进来就是有环。"""
    waiting = {node_id: len(incoming[node_id]) for node_id in nodes}
    layers = {node_id: 0 for node_id, count in waiting.items() if count == 0}
    queue = deque(sorted(layers))
    placed = 0
    while queue:
        current = queue.popleft()
        placed += 1
        for index in outgoing[current]:
            target = edges[index].target
            layers[target] = max(layers.get(target, 0), layers[current] + 1)
            waiting[target] -= 1
            if waiting[target] == 0:
                queue.append(target)
    if placed != len(nodes):
        raise PlanError("图里有环，不能执行")
    return layers


def _stream_splits(
    nodes: Mapping[str, PlannedNode],
    edges: Sequence[PlannedEdge],
    incoming: Mapping[str, tuple[int, ...]],
    answer_id: str,
) -> dict[str, StreamSplit]:
    """回复节点的每个直接上游 S：能流式转发、只有 out 出口、模板里引用了 S.text。"""
    answer = nodes[answer_id].node
    segments = template_segments(answer.config.text if isinstance(answer, AnswerNode) else "")
    splits: dict[str, StreamSplit] = {}
    for index in incoming[answer_id]:
        source = nodes[edges[index].source]
        if source.type not in STREAM_SOURCE_TYPES or source.handles != (HANDLE_OUT,):
            continue
        split = _split_at(segments, source.id)
        if split is not None:
            splits[source.id] = split
    return splits


def _split_at(segments: Sequence[Segment], source_id: str) -> StreamSplit | None:
    for index, segment in enumerate(segments):
        if (
            isinstance(segment, RefSegment)
            and segment.namespace == source_id
            and segment.name == STREAM_OUTPUT
        ):
            prefix = segments_text(segments[:index])
            return StreamSplit(
                prefix=prefix,
                suffix=segments_text(segments[index + 1 :]),
                prefix_refs=template_refs(prefix),
            )
    return None
