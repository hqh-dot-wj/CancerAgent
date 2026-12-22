"""容器里不能暂停（docs/design/agent-v1.md 第 28.3、28.4 节）。

容器里（parent_id 不为空）的工具节点选了要确认的操作，或智能体节点绑的工具里有要确认的操作：
CONTAINER_PAUSE_UNSUPPORTED，工具节点报在 /config/operation，智能体节点报在
/config/tool_binding_ids，一个节点只报一次。toolhub 已经报了问题的引用不再查。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import Graph
from app.agent.enums import AgentKind
from app.agent.validation import Issue, IssueCode
from app.agent.validation.tool_resources import ToolhubCheck
from app.iam.principal import Principal
from app.toolhub.service import BindingIssue
from tests.helpers.agent_app import CHAT_MODEL
from tests.helpers.toolhub_fakes import FakeToolhub, operation

pytestmark = pytest.mark.unit

AGENT_ID = "agt_1"
USER = Principal(
    user_id="u_editor", username="editor", display_name="编辑", permissions=frozenset()
)
CONTAINER = "each"
TOOLHUB = FakeToolhub(
    bindings={
        "b_crm": (
            operation("b_crm", "search"),
            operation("b_crm", "create", side_effect=True),
            operation("b_crm", "remove", requires_confirmation=True),
        ),
        "b_mail": (operation("b_mail", "send", requires_confirmation=True),),
        "b_read": (operation("b_read", "fetch"),),
    }
)


def tool(node_id: str, op: str, *, inside: bool = True) -> dict[str, Any]:
    config = {"binding_id": "b_crm", "operation": op}
    return {
        "id": node_id,
        "type": "tool",
        "parent_id": CONTAINER if inside else None,
        "config": config,
    }


def agent(node_id: str, *binding_ids: str, inside: bool = True) -> dict[str, Any]:
    config = {
        "model": {"model_or_route": CHAT_MODEL},
        "query": "{{#start.query#}}",
        "tool_binding_ids": list(binding_ids),
    }
    return {
        "id": node_id,
        "type": "agent",
        "parent_id": CONTAINER if inside else None,
        "config": config,
    }


def graph(*nodes: dict[str, Any]) -> Graph:
    """start → 迭代 → answer；nodes 放进迭代里（或外面），校验只看 parent_id。"""
    each = {"id": CONTAINER, "type": "iteration"}
    ordered = [{"id": "start", "type": "start"}, each, *nodes, {"id": "answer", "type": "answer"}]
    edges = [
        {"source": "start", "source_handle": "out", "target": CONTAINER},
        {"source": CONTAINER, "source_handle": "out", "target": "answer"},
    ]
    return Graph.model_validate(
        {"dsl_version": 1, "kind": "chat", "nodes": ordered, "edges": edges}
    )


async def pauses(target: Graph, toolhub: FakeToolhub = TOOLHUB) -> list[tuple[Any, ...]]:
    check = ToolhubCheck(toolhub, agent_id=AGENT_ID, principal=USER)
    issues: list[Issue] = await check.check(target, AgentKind.CHAT, with_permissions=True)
    return [
        (issue.node_id, issue.path, issue.params)
        for issue in issues
        if issue.code == IssueCode.CONTAINER_PAUSE_UNSUPPORTED
    ]


async def test_tool_nodes_inside_containers() -> None:
    target = graph(
        tool("t_search", "search"),
        tool("t_create", "create"),
        tool("t_remove", "remove"),
        tool("t_outside", "remove", inside=False),
    )
    assert await pauses(target) == [
        ("t_create", "/config/operation", {"binding_id": "b_crm", "operation": "create"}),
        ("t_remove", "/config/operation", {"binding_id": "b_crm", "operation": "remove"}),
    ]


async def test_agent_nodes_inside_containers_report_once() -> None:
    target = graph(
        agent("a_inside", "b_read", "b_crm", "b_mail"),
        agent("a_calm", "b_read", inside=False),
        agent("a_outside", "b_mail", inside=False),
    )
    params = {"binding_id": "b_crm", "operation": "create"}
    assert await pauses(target) == [("a_inside", "/config/tool_binding_ids", params)]


async def test_refs_toolhub_already_flagged_are_skipped() -> None:
    flagged = FakeToolhub(
        bindings=TOOLHUB.bindings,
        issues=[
            BindingIssue("b_crm", "remove", "TOOL_OPERATION_PENDING_REVIEW"),
            BindingIssue("b_crm", None, "TOOL_NOT_USABLE"),
        ],
    )
    target = graph(tool("t_remove", "remove"), agent("a_inside", "b_crm", "b_mail"))
    params = {"binding_id": "b_mail", "operation": "send"}
    assert await pauses(target, flagged) == [("a_inside", "/config/tool_binding_ids", params)]
