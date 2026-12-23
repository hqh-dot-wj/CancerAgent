"""发布时能看出来的「不能暂停」（docs/design/agent-v1.md 第 28.3、28.4 节）。不查库。

容器里的节点和子运行都不能暂停，引擎遇到了按 PAUSE_UNSUPPORTED 失败；发布时能看出来的先拦住：

- 容器内（parent_id 不为空）的工具节点选的操作要确认：CONTAINER_PAUSE_UNSUPPORTED，
  路径 /config/operation；容器内的智能体节点绑的工具里有要确认的操作：同一个码，
  路径 /config/tool_binding_ids。带的技能里有要确认的脚本同样报，路径是 skill_binding_ids，
  技能节点是 /config/skill_binding_id。一个节点只报一次，参数是第一项要确认的 binding_id、
  operation；
- 子流程、智能体工具的目标能暂停（snapshot_pauses）：SUBFLOW_PAUSE_UNSUPPORTED，由 subflows.py 报。

要不要确认看 describe_bindings、describe_skills 给的 requires_confirmation（副作用或绑定设了
需确认）；toolhub 已经报了问题的引用不再查，先把绑定和操作修好。
"""

from __future__ import annotations

from collections.abc import Collection

from app.agent.dsl import AnyNode, Graph, NodeType, Snapshot
from app.agent.dsl.nodes.skill import SKILL_BINDING_PATH
from app.agent.dsl.scope import nodes_by_id
from app.agent.validation.report import Issue, IssueCode, make_issue
from app.agent.validation.tool_uses import BindingRef, BindingUse, Described, ToolUses
from app.agent.validation.tools import BINDING_IDS_PATH, OPERATION_PATH, SKILL_BINDING_IDS_PATH

__all__ = ["container_pause_issues", "snapshot_pauses"]


def _confirming(use: BindingUse, described: Described) -> str | None:
    """这处引用里第一项要确认的操作；智能体节点整体用绑定，看它的全部可调用操作。"""
    for item in described.get(use.binding_id, ()):
        if item.requires_confirmation and use.operation in (None, item.operation):
            return item.operation
    return None


def _pause_path(node: AnyNode, use: BindingUse) -> str:
    if use.skill:
        return SKILL_BINDING_PATH if node.type == NodeType.SKILL else SKILL_BINDING_IDS_PATH
    return BINDING_IDS_PATH if use.operation is None else OPERATION_PATH


def _pause_issue(path: str, use: BindingUse, operation: str) -> Issue:
    params = {"binding_id": use.binding_id, "operation": operation}
    return make_issue(
        IssueCode.CONTAINER_PAUSE_UNSUPPORTED, node_id=use.node_id, path=path, params=params
    )


def container_pause_issues(
    graph: Graph, uses: ToolUses, described: Described, flagged: Collection[BindingRef]
) -> list[Issue]:
    """flagged 是 toolhub 已经报了问题的引用。"""
    nodes = nodes_by_id(graph)
    reported: set[str] = set()
    issues: list[Issue] = []
    for use in uses.bindings:
        node = nodes.get(use.node_id)
        if node is None or node.parent_id is None:
            continue
        if use.ref in flagged or use.node_id in reported:
            continue
        operation = _confirming(use, described)
        if operation is not None:
            reported.add(use.node_id)
            issues.append(_pause_issue(_pause_path(node, use), use, operation))
    return issues


def snapshot_pauses(snapshot: Snapshot) -> bool:
    """这个版本跑起来会不会暂停：图里有人工输入节点，或者快照 bindings 里有要确认的操作。"""
    if any(node.type == NodeType.HUMAN_INPUT for node in snapshot.graph.nodes):
        return True
    bindings = snapshot.bindings.values()
    return any(item.requires_confirmation for binding in bindings for item in binding.operations)
