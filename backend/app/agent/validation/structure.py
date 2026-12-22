"""结构校验（docs/design/agent-v1.md 第 13.1 节）。

按顺序分步查，前面一步有 error 级问题就不往下查，免得一个错误引出一串问题；同一步里的问题一次报全：

1. 节点：类型在当前里程碑可用，没放错智能体类型；恰好一个开始节点，对话型至少一个回复，
   任务型恰好一个结束；保留的节点 id；不支持错误策略的节点不能填，还没开放的功能；
   条件、类别和人工输入按钮的 id（它们就是出口名）和问题分类的类别数。
2. 连线：两端的节点存在，出口是源节点有的。
3. 容器（第 28.2 节，containers.py）：parent_id 指向迭代或循环，容器里不放不能放的节点，
   连线不跨容器的边界。
4. 无环：Kahn 算法删不掉的节点里，在环上的每个报一条。
5. 可达：主图从开始节点、容器内从容器的 body 走得到；主图上走得到的节点都能走到回复或
   结束节点，容器内的不要求。
6. 没连线的出口（warning）；容器内没有出线的节点是一轮的终点，不报。
7. 取值：图上的 limits，以及会话变量、各节点配置和错误策略的必填、范围、名字（values.py）。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from app.agent.dsl.graph import Edge, Graph, GraphLimits, LimitBounds
from app.agent.dsl.node_base import Milestone, NodeSpec, NodeType
from app.agent.dsl.nodes import (
    NODE_SPECS,
    AgentNode,
    AnyNode,
    HumanInputNode,
    IfElseNode,
    QuestionClassifierNode,
    milestone_reached,
    node_handles,
)
from app.agent.dsl.scope import (
    GraphLinks,
    container_parents,
    graph_links,
    nodes_by_id,
    reachable,
)
from app.agent.dsl.types import HANDLE_ELSE, RESERVED_HANDLES, RESERVED_NODE_IDS, START_NODE_ID
from app.agent.enums import AgentKind
from app.agent.validation.containers import (
    PARENT_PATH,
    Parents,
    container_issues,
    reached,
    round_ends,
    scoped_links,
)
from app.agent.validation.ordering import sort_issues
from app.agent.validation.report import Issue, IssueCode, IssueEdge, has_errors, make_issue
from app.agent.validation.values import check_values

__all__ = [
    "FEATURE_CONTAINER",
    "FEATURE_ERROR_DEFAULT",
    "FEATURE_ERROR_FAIL_BRANCH",
    "FEATURE_ERROR_RETRY",
    "FEATURE_MILESTONES",
    "FEATURE_TOOL_BINDINGS",
    "check_structure",
]

# FEATURE_UNAVAILABLE 的 params.feature，前端按它翻译
FEATURE_ERROR_RETRY = "error_retry"
FEATURE_ERROR_DEFAULT = "error_default"
FEATURE_ERROR_FAIL_BRANCH = "error_fail_branch"
FEATURE_TOOL_BINDINGS = "tool_bindings"
FEATURE_CONTAINER = "container"
# 各功能从哪个里程碑起可用（第 2.8、3.2、3.4 节）
FEATURE_MILESTONES: Mapping[str, Milestone] = MappingProxyType(
    {
        FEATURE_ERROR_RETRY: "M2.4",
        FEATURE_ERROR_DEFAULT: "M2.4",
        FEATURE_ERROR_FAIL_BRANCH: "M2.4",
        FEATURE_TOOL_BINDINGS: "M2.3",
        FEATURE_CONTAINER: "M2.4",
    }
)
_ON_ERROR_FEATURES: Mapping[str, str] = MappingProxyType(
    {"default": FEATURE_ERROR_DEFAULT, "fail_branch": FEATURE_ERROR_FAIL_BRANCH}
)
# 变量的命名空间，只有开始节点能叫 start
_NAMESPACE_IDS = RESERVED_NODE_IDS | {START_NODE_ID}
CLASSES_MIN = 2


@dataclass(frozen=True, slots=True)
class _Context:
    graph: Graph
    kind: AgentKind
    bounds: LimitBounds
    nodes: Mapping[str, AnyNode]
    links: GraphLinks
    parents: Parents

    @property
    def terminal_type(self) -> NodeType:
        """路径的终点：对话型是回复节点，任务型是结束节点。"""
        return NodeType.ANSWER if self.kind == AgentKind.CHAT else NodeType.END


def check_structure(graph: Graph, kind: AgentKind, bounds: LimitBounds) -> list[Issue]:
    """按 13.1 的顺序检查，前面一步出错就不往下查。

    图上的 limits 按 bounds 查：每项不填或在 1 到 bound.max 之间，否则 FIELD_INVALID，
    node_id 为空，path 为 /limits/<名字>。返回前按节点顺序和路径排好。
    """
    nodes = nodes_by_id(graph)
    context = _Context(
        graph=graph,
        kind=kind,
        bounds=bounds,
        nodes=nodes,
        links=graph_links(graph),
        parents=container_parents(nodes),
    )
    found: list[Issue] = []
    for step in _STEPS:
        found.extend(step(context))
        if has_errors(found):
            break
    return sort_issues(graph, found)


# ---------------------------------------------------------------- 1 节点


def _check_nodes(context: _Context) -> list[Issue]:
    found = _check_counts(context)
    for node in context.graph.nodes:
        found.extend(_node_issues(context.kind, node))
    return found


def _check_counts(context: _Context) -> list[Issue]:
    """恰好一个开始节点；对话型至少一个回复，任务型恰好一个结束。"""
    nodes = context.graph.nodes
    starts = sum(1 for node in nodes if node.type == NodeType.START)
    found: list[Issue] = []
    if starts == 0:
        found.append(make_issue(IssueCode.START_MISSING))
    elif starts > 1:
        found.append(make_issue(IssueCode.START_DUPLICATE))
    terminals = [node for node in nodes if node.type == context.terminal_type]
    if not terminals:
        # 一个终点都没有，哪条路径都走不到：报一条整张图的，不逐个节点报
        found.append(make_issue(IssueCode.PATH_NOT_TERMINATED))
    elif context.kind == AgentKind.TASK:
        # 结束节点给出整次运行的输出，只能有一个。没有专门的问题码，报在多出来的节点上
        found.extend(make_issue(IssueCode.FIELD_INVALID, node_id=node.id) for node in terminals[1:])
    return found


def _node_issues(kind: AgentKind, node: AnyNode) -> list[Issue]:
    spec = NODE_SPECS[node.type]
    params = {"node_type": node.type.value}
    if not milestone_reached(spec.milestone):
        return [make_issue(IssueCode.NODE_TYPE_UNAVAILABLE, node_id=node.id, params=params)]
    if kind not in spec.kinds:
        return [make_issue(IssueCode.KIND_NODE_MISMATCH, node_id=node.id, params=params)]
    return [
        *_reserved_id(node),
        *_policy_features(node, spec),
        *_binding_features(node),
        *_outlet_ids(node),
    ]


def _reserved_id(node: AnyNode) -> list[Issue]:
    """节点 id 就是引用的命名空间（第 2.2 节）：别的节点不能用 sys、conv、start。

    开始节点的 id 在 schema 里固定为 start，不用再查。
    """
    if node.type == NodeType.START or node.id not in _NAMESPACE_IDS:
        return []
    return [make_issue(IssueCode.FIELD_INVALID, node_id=node.id, path="/id")]


def _policy_features(node: AnyNode, spec: NodeSpec[Any]) -> list[Issue]:
    """不支持错误策略的节点（含迭代、循环）不能填（第 2.8 节）。

    重试、出错后输出默认值、走失败分支从 M2.4 起可用，之前报 FEATURE_UNAVAILABLE；
    可用以后各项的取值在第 7 步查（policy.py）。
    """
    policy = node.error_policy
    if policy is None:
        return []
    if not spec.supports_error_policy:
        return [make_issue(IssueCode.FIELD_INVALID, node_id=node.id, path="/error_policy")]
    found: list[Issue] = []
    if policy.retry is not None:
        found.extend(_unavailable(node.id, FEATURE_ERROR_RETRY, "/error_policy/retry"))
    feature = _ON_ERROR_FEATURES.get(policy.on_error)
    if feature is not None:
        found.extend(_unavailable(node.id, feature, "/error_policy/on_error"))
    return found


def _binding_features(node: AnyNode) -> list[Issue]:
    if isinstance(node, AgentNode) and node.config.tool_binding_ids:
        return _unavailable(node.id, FEATURE_TOOL_BINDINGS, "/config/tool_binding_ids")
    return []


def _unavailable(node_id: str, feature: str, path: str) -> list[Issue]:
    if milestone_reached(FEATURE_MILESTONES[feature]):
        return []
    params = {"feature": feature}
    return [make_issue(IssueCode.FEATURE_UNAVAILABLE, node_id=node_id, path=path, params=params)]


def _outlet_ids(node: AnyNode) -> list[Issue]:
    """条件、类别和人工输入按钮的 id 就是出口名：不能用保留名，也不能重复（第 2.3 节）。

    按钮至少一个在第 7 步查（同条件分支）：没有按钮时还有 timeout 出口，连得出线。
    """
    found: list[Issue] = []
    if isinstance(node, IfElseNode):
        base, ids = "/config/cases", [case.id for case in node.config.cases]
    elif isinstance(node, QuestionClassifierNode):
        base, ids = "/config/classes", [item.id for item in node.config.classes]
        found.extend(_class_count(node.id, len(ids)))
    elif isinstance(node, HumanInputNode):
        base, ids = "/config/actions", [item.id for item in node.config.actions]
    else:
        return []
    seen: set[str] = set()
    for index, outlet in enumerate(ids):
        code = None
        if outlet in RESERVED_HANDLES:
            code = IssueCode.HANDLE_RESERVED
        elif outlet in seen:
            code = IssueCode.NAME_DUPLICATE
        if code is not None:
            path = f"{base}/{index}/id"
            found.append(make_issue(code, node_id=node.id, path=path, params={"name": outlet}))
        seen.add(outlet)
    return found


def _class_count(node_id: str, count: int) -> list[Issue]:
    """问题分类要 2–20 个类别（上限在 schema 里）。

    类别就是出口，放到第 7 步查的话，没有类别的节点连不出线，先被第 5 步的「走不到回复」盖住。
    """
    if count >= CLASSES_MIN:
        return []
    code = IssueCode.FIELD_REQUIRED if count == 0 else IssueCode.FIELD_INVALID
    return [make_issue(code, node_id=node_id, path="/config/classes")]


# ---------------------------------------------------------------- 2 连线、3 容器


def _check_edges(context: _Context) -> list[Issue]:
    found: list[Issue] = []
    for edge in context.graph.edges:
        issue = _edge_issue(context.nodes, edge)
        if issue is not None:
            found.append(issue)
    return found


def _edge_issue(nodes: Mapping[str, AnyNode], edge: Edge) -> Issue | None:
    marker = IssueEdge(source=edge.source, source_handle=edge.source_handle, target=edge.target)
    source = nodes.get(edge.source)
    if source is None or edge.target not in nodes:
        # node_id 给还在的那一端，前端据此定位；两端都不在时为 null
        anchor = next((end for end in (edge.source, edge.target) if end in nodes), None)
        return make_issue(IssueCode.EDGE_DANGLING, node_id=anchor, edge=marker)
    if edge.source_handle not in node_handles(source):
        params = {"handle": edge.source_handle}
        return make_issue(IssueCode.HANDLE_UNKNOWN, node_id=source.id, params=params, edge=marker)
    return None


def _check_containers(context: _Context) -> list[Issue]:
    """规则见 containers.py。M2.4 之前没有容器，填了 parent_id 的按「功能还不能用」报。"""
    if milestone_reached(FEATURE_MILESTONES[FEATURE_CONTAINER]):
        return container_issues(context.graph, context.nodes, context.parents)
    found: list[Issue] = []
    for node in context.graph.nodes:
        if node.parent_id is not None:
            found.extend(_unavailable(node.id, FEATURE_CONTAINER, PARENT_PATH))
    return found


# ---------------------------------------------------------------- 4 无环、5 可达、6 出口


def _check_cycles(context: _Context) -> list[Issue]:
    leftover = _kahn_leftover(context.links)
    successors = context.links.successors
    # 删不掉的节点也可能只是在环的下游；能走回自己的才在环上
    return [
        make_issue(IssueCode.CYCLE, node_id=node_id)
        for node_id in context.nodes
        if node_id in leftover and node_id in reachable(successors[node_id], successors)
    ]


def _kahn_leftover(links: GraphLinks) -> set[str]:
    pending = {node_id: len(sources) for node_id, sources in links.predecessors.items()}
    queue = deque(node_id for node_id, count in pending.items() if count == 0)
    while queue:
        for target in links.successors[queue.popleft()]:
            pending[target] -= 1
            if pending[target] == 0:
                queue.append(target)
    return {node_id for node_id, count in pending.items() if count > 0}


def _check_reachability(context: _Context) -> list[Issue]:
    """走不到的只报 NODE_UNREACHABLE；主图上走得到却走不到终点的报 PATH_NOT_TERMINATED。

    主图从开始节点走，容器内从容器的 body 走，都只沿同一作用域里的连线（containers.py）。
    """
    parents = context.parents
    scoped = scoped_links(context.links, parents)
    from_start = reached(context.graph, scoped, parents)
    terminal_type = context.terminal_type
    ends = [
        node_id
        for node_id, node in context.nodes.items()
        if node.type == terminal_type and parents[node_id] is None
    ]
    to_end = reachable(ends, scoped.predecessors)
    found: list[Issue] = []
    for node_id in context.nodes:
        if node_id not in from_start:
            found.append(make_issue(IssueCode.NODE_UNREACHABLE, node_id=node_id))
        elif parents[node_id] is None and node_id not in to_end:
            found.append(make_issue(IssueCode.PATH_NOT_TERMINATED, node_id=node_id))
    return found


def _check_outlets(context: _Context) -> list[Issue]:
    connected = {(edge.source, edge.source_handle) for edge in context.graph.edges}
    ends = round_ends(context.graph, context.parents)
    found: list[Issue] = []
    for node_id, node in context.nodes.items():
        if node_id in ends:
            continue
        missing = [out for out in _expected_outlets(node) if (node_id, out) not in connected]
        found.extend(
            make_issue(IssueCode.OUTLET_UNCONNECTED, node_id=node_id, params={"handle": handle})
            for handle in missing
        )
    return found


def _expected_outlets(node: AnyNode) -> tuple[str, ...]:
    """该连线的出口。回复节点排在最后时出口不接是常态，条件分支的 else 不接是常见写法。"""
    if node.type == NodeType.ANSWER:
        return ()
    handles = dict.fromkeys(node_handles(node))
    if node.type == NodeType.IF_ELSE:
        handles.pop(HANDLE_ELSE, None)
    return tuple(handles)


# ---------------------------------------------------------------- 7 取值


def _check_values(context: _Context) -> list[Issue]:
    graph = context.graph
    return [*_limit_issues(graph.limits, context.bounds), *check_values(graph, context.kind)]


def _limit_issues(limits: GraphLimits, bounds: LimitBounds) -> list[Issue]:
    """每项不填，或者在 1 到上限之间；上限由调用方按智能体的类型算好传入。"""
    items = (
        ("max_node_executions", limits.max_node_executions, bounds.max_node_executions.max),
        ("timeout_seconds", limits.timeout_seconds, bounds.timeout_seconds.max),
        ("max_run_tokens", limits.max_run_tokens, bounds.max_run_tokens.max),
    )
    return [
        make_issue(IssueCode.FIELD_INVALID, path=f"/limits/{name}")
        for name, value, upper in items
        if value is not None and not 1 <= value <= upper
    ]


_STEPS: tuple[Callable[[_Context], list[Issue]], ...] = (
    _check_nodes,
    _check_edges,
    _check_containers,
    _check_cycles,
    _check_reachability,
    _check_outlets,
    _check_values,
)
