"""校验的编排（docs/design/agent-v1.md 第 4、13 节）：结构 → 引用 → 资源，前一步有 error 就停。

结构和引用校验由 A1 实现，这里用替身代替，只测编排。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from app.agent.dsl import Graph, LimitBounds, default_graph, limit_bounds
from app.agent.enums import AgentKind
from app.agent.validation import (
    Issue,
    IssueCode,
    ResourceCheck,
    make_issue,
    refs,
    structure,
    validate_draft,
    validate_for_publish,
)

pytestmark = pytest.mark.unit

STRUCTURE_ERROR = make_issue(IssueCode.NODE_UNREACHABLE, node_id="agent")
STRUCTURE_WARNING = make_issue(IssueCode.OUTLET_UNCONNECTED, node_id="if_1", params={"handle": "a"})
REF_ERROR = make_issue(IssueCode.REF_UNTRUSTED, node_id="agent", path="/config/system_prompt")
RESOURCE_ERROR = make_issue(IssueCode.MODEL_NOT_FOUND, node_id="agent", params={"model": "m"})


@dataclass
class Calls:
    structure: list[AgentKind] = field(default_factory=list)
    refs: list[AgentKind] = field(default_factory=list)


@dataclass
class FakeResources:
    issues: list[Issue] = field(default_factory=list)
    calls: list[tuple[AgentKind, bool]] = field(default_factory=list)

    async def check(self, graph: Graph, *, kind: AgentKind, with_permissions: bool) -> list[Issue]:
        self.calls.append((kind, with_permissions))
        return list(self.issues)


def install(
    monkeypatch: pytest.MonkeyPatch, *, found: list[Issue], ref_found: list[Issue]
) -> Calls:
    calls = Calls()

    def fake_structure(graph: Graph, kind: AgentKind, bounds: LimitBounds) -> list[Issue]:
        calls.structure.append(kind)
        return list(found)

    def fake_refs(graph: Graph, kind: AgentKind) -> list[Issue]:
        calls.refs.append(kind)
        return list(ref_found)

    monkeypatch.setattr(structure, "check_structure", fake_structure)
    monkeypatch.setattr(refs, "check_refs", fake_refs)
    return calls


def graph() -> Graph:
    return default_graph(AgentKind.CHAT)


BOUNDS = limit_bounds(max_node_executions=100, timeout_seconds=300, max_run_tokens=200_000)


async def test_structure_error_stops_before_refs_and_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = install(monkeypatch, found=[STRUCTURE_WARNING, STRUCTURE_ERROR], ref_found=[])
    resources = FakeResources()
    issues = await validate_for_publish(
        graph(), kind=AgentKind.CHAT, bounds=BOUNDS, resources=resources
    )
    assert issues == [STRUCTURE_WARNING, STRUCTURE_ERROR]
    assert (calls.structure, calls.refs, resources.calls) == ([AgentKind.CHAT], [], [])


async def test_ref_error_stops_before_resources(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = install(monkeypatch, found=[STRUCTURE_WARNING], ref_found=[REF_ERROR])
    resources = FakeResources(issues=[RESOURCE_ERROR])
    issues = await validate_draft(graph(), kind=AgentKind.TASK, bounds=BOUNDS, resources=resources)
    assert issues == [STRUCTURE_WARNING, REF_ERROR]
    assert calls.refs == [AgentKind.TASK]
    assert resources.calls == []


@pytest.mark.parametrize(("scope", "with_permissions"), [("draft", False), ("publish", True)])
async def test_resources_run_last_and_issues_keep_order(
    monkeypatch: pytest.MonkeyPatch, scope: str, with_permissions: bool
) -> None:
    """warning 不拦，资源照样查；保存草稿只查存在性，发布连使用权一起查。"""
    install(monkeypatch, found=[STRUCTURE_WARNING], ref_found=[])
    resources = FakeResources(issues=[RESOURCE_ERROR])
    run = validate_draft if scope == "draft" else validate_for_publish
    issues = await run(graph(), kind=AgentKind.CHAT, bounds=BOUNDS, resources=resources)
    assert issues == [STRUCTURE_WARNING, RESOURCE_ERROR]
    assert resources.calls == [(AgentKind.CHAT, with_permissions)]


async def test_clean_graph_has_no_issues(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, found=[], ref_found=[])
    resources: ResourceCheck = FakeResources()
    found = await validate_draft(graph(), kind=AgentKind.CHAT, bounds=BOUNDS, resources=resources)
    assert found == []
