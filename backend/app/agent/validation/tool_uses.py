"""图和快照里对工具绑定、技能绑定、HTTP 目标的引用，以及快照的 bindings（agent-v1.md 第 12.3 节）。

不查库：资源校验（tool_resources.py）按这里的清单问 toolhub，编快照时按这里的规则记 bindings 和
resources 里的 ID，toolhub 的引用源（binding_refs.py）认的也是同一套引用。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from app.agent.dsl import (
    AgentNode,
    Graph,
    HttpAuthCredential,
    HttpRequestNode,
    SkillNode,
    Snapshot,
    SnapshotBinding,
    SnapshotBindingOperation,
    ToolNode,
)
from app.agent.dsl.nodes.skill import SKILL_BINDING_PATH
from app.agent.validation.common import blank
from app.agent.validation.tools import (
    BINDING_IDS_PATH,
    BINDING_PATH,
    OPERATION_PATH,
    SKILL_BINDING_IDS_PATH,
)
from app.toolhub.service import OperationDescriptor

__all__ = [
    "BindingRef",
    "BindingUse",
    "Described",
    "HttpTarget",
    "HttpUse",
    "ToolUses",
    "compile_bindings",
    "graph_tool_uses",
    "snapshot_tool_uses",
]

type Described = Mapping[str, tuple[OperationDescriptor, ...]]
type BindingRef = tuple[str, str | None]
type HttpTarget = tuple[str, str | None]


# ---------------------------------------------------------------- 引用


@dataclass(frozen=True, slots=True)
class BindingUse:
    """图里一处绑定的引用。operation 为 None 表示整体使用：智能体节点的工具，以及技能。"""

    node_id: str
    binding_id: str
    operation: str | None
    path: str  # 绑定一级的问题
    operation_path: str  # 操作一级的问题
    skill: bool = False  # 智能体节点的 skill_binding_ids、技能节点

    @property
    def ref(self) -> BindingRef:
        return (self.binding_id, self.operation)


@dataclass(frozen=True, slots=True)
class HttpUse:
    """HTTP 请求节点：地址模板原样（toolhub 自己截写死的部分，8.5），以及选的凭据。"""

    node_id: str
    url: str
    credential_id: str | None

    @property
    def target(self) -> HttpTarget:
        return (self.url, self.credential_id)


@dataclass(frozen=True, slots=True)
class ToolUses:
    bindings: tuple[BindingUse, ...] = ()
    http: tuple[HttpUse, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.bindings or self.http)

    @property
    def binding_ids(self) -> list[str]:
        return list(dict.fromkeys(use.binding_id for use in self.bindings))

    @property
    def credential_ids(self) -> list[str]:
        return list(dict.fromkeys(use.credential_id for use in self.http if use.credential_id))


def _whole_uses(
    node_id: str, binding_ids: Sequence[str], base: str, *, skill: bool
) -> list[BindingUse]:
    """没填的、重复的由取值校验报过，这里各取第一处。"""
    first: dict[str, int] = {}
    for index, binding_id in enumerate(binding_ids):
        if not blank(binding_id):
            first.setdefault(binding_id, index)
    return [
        BindingUse(node_id, binding_id, None, f"{base}/{i}", f"{base}/{i}", skill=skill)
        for binding_id, i in first.items()
    ]


def _agent_uses(node: AgentNode) -> list[BindingUse]:
    config = node.config
    return [
        *_whole_uses(node.id, config.tool_binding_ids, BINDING_IDS_PATH, skill=False),
        *_whole_uses(node.id, config.skill_binding_ids, SKILL_BINDING_IDS_PATH, skill=True),
    ]


def _skill_uses(node: SkillNode) -> list[BindingUse]:
    binding_id, path = node.config.skill_binding_id, SKILL_BINDING_PATH
    if blank(binding_id):
        return []
    return [BindingUse(node.id, binding_id, None, path, path, skill=True)]


def _tool_uses(node: ToolNode) -> list[BindingUse]:
    config = node.config
    if blank(config.binding_id) or blank(config.operation):
        return []
    return [BindingUse(node.id, config.binding_id, config.operation, BINDING_PATH, OPERATION_PATH)]


def _http_uses(node: HttpRequestNode) -> list[HttpUse]:
    config = node.config
    if blank(config.url):
        return []
    auth = config.auth
    credential = auth.credential_id if isinstance(auth, HttpAuthCredential) else ""
    return [HttpUse(node.id, config.url, None if blank(credential) else credential)]


def graph_tool_uses(graph: Graph) -> ToolUses:
    """按节点顺序列出引用；没填的不算（发布时由取值校验报必填）。"""
    bindings: list[BindingUse] = []
    http: list[HttpUse] = []
    for node in graph.nodes:
        if isinstance(node, AgentNode):
            bindings.extend(_agent_uses(node))
        elif isinstance(node, ToolNode):
            bindings.extend(_tool_uses(node))
        elif isinstance(node, SkillNode):
            bindings.extend(_skill_uses(node))
        elif isinstance(node, HttpRequestNode):
            http.extend(_http_uses(node))
    return ToolUses(tuple(bindings), tuple(http))


def _recorded(use: BindingUse, recorded: Mapping[str, SnapshotBinding]) -> list[BindingUse]:
    """智能体节点按快照里记的操作逐个查；快照里没记操作的（不该出现）按整体查。

    技能也按整体查：脚本跟着当前版本走，升级以后不再有的脚本不算问题。
    """
    if use.operation is not None or use.skill:
        return [use]
    binding = recorded.get(use.binding_id)
    names = [] if binding is None else [item.operation for item in binding.operations]
    return [replace(use, operation=name) for name in names] or [use]


def snapshot_tool_uses(snapshot: Snapshot) -> ToolUses:
    """运行时复查的清单：地址、凭据和工具节点的操作取自快照的图，智能体节点的操作取自 bindings。"""
    uses = graph_tool_uses(snapshot.graph)
    bindings = [item for use in uses.bindings for item in _recorded(use, snapshot.bindings)]
    return ToolUses(tuple(bindings), uses.http)


# ---------------------------------------------------------------- 快照的 bindings


def _snapshot_operation(item: OperationDescriptor) -> SnapshotBindingOperation:
    return SnapshotBindingOperation(
        operation=item.operation,
        function_name=item.function_name,
        requires_confirmation=item.requires_confirmation,
    )


def compile_bindings(
    uses: Sequence[BindingUse], described: Described
) -> dict[str, SnapshotBinding]:
    """每个用到的绑定一项（第 12.3 节）：智能体节点整体用的、技能的记下全部可调用的操作，
    只被工具节点用的记它们选的操作；顺序同 describe_bindings。同一个绑定合并成一项。
    described 里技能绑定的操作就是它的脚本。
    """
    whole = {use.binding_id for use in uses if use.operation is None}
    picked = {use.ref for use in uses}
    compiled: dict[str, SnapshotBinding] = {}
    for binding_id in dict.fromkeys(use.binding_id for use in uses):
        operations = [
            _snapshot_operation(item)
            for item in described.get(binding_id, ())
            if binding_id in whole or (binding_id, item.operation) in picked
        ]
        compiled[binding_id] = SnapshotBinding(operations=operations)
    return compiled
