"""编译快照（docs/design/agent-v1.md 第 12.3、17 节）：发布和调试共用 compile_snapshot。

- 按发布的标准校验，有 error 级问题抛 400 GRAPH_INVALID，带 issues；warning 不拦；
- limits：图上填了的用图上的，没填的用平台默认值；范围按 kind 的 limit_bounds 查；
- 资源清单来自检查器（同一个检查器、同一次描述查询）；
- 版本里存的快照读出来时 graph 先经 migrate。
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.agent.dsl import (
    DSL_VERSION,
    LIMIT_MAX_FACTOR,
    Graph,
    SnapshotLimits,
    SnapshotResources,
    default_graph,
)
from app.agent.enums import AgentKind
from app.agent.validation import IssueCode, IssueLevel, make_issue
from app.agent.versions import compile_snapshot, merge_limits, parse_snapshot
from app.core.config import Settings
from app.core.errors import AppError
from tests.helpers.agent_app import CHAT_MODEL, StaticChecker, graph_with_model

pytestmark = pytest.mark.unit

PUBLISHER = "u_publisher"
RESOURCES = SnapshotResources(models=[CHAT_MODEL], routes=["@chat"], knowledge_bases=["kb-1"])


@pytest.fixture
def settings(test_settings: Settings) -> Settings:
    return test_settings.model_copy(
        update={
            "runtime_chat_max_node_executions": 100,
            "runtime_chat_timeout_seconds": 300,
            "runtime_chat_max_run_tokens": 200_000,
        }
    )


async def _compile(graph: Graph, settings: Settings, checker: StaticChecker) -> Any:
    return await compile_snapshot(
        graph,
        kind=graph.kind,
        settings=settings,
        checker=checker,
        published_by=PUBLISHER,
    )


def test_merge_limits_prefers_the_graph() -> None:
    data = default_graph(AgentKind.CHAT).model_dump(mode="json")
    data["limits"] = {"max_node_executions": 30, "timeout_seconds": None, "max_run_tokens": 0}
    defaults = SnapshotLimits(max_node_executions=100, timeout_seconds=300, max_run_tokens=9)
    merged = merge_limits(Graph.model_validate(data), defaults)
    # 0 也是填了：只有 None 才用默认值
    assert merged == SnapshotLimits(max_node_executions=30, timeout_seconds=300, max_run_tokens=0)


async def test_compile_builds_the_snapshot(settings: Settings) -> None:
    data = graph_with_model().model_dump(mode="json")
    data["limits"]["timeout_seconds"] = 120
    graph = Graph.model_validate(data)
    checker = StaticChecker(resources=RESOURCES)
    snapshot = await _compile(graph, settings, checker)
    assert snapshot.dsl_version == DSL_VERSION
    assert snapshot.kind == AgentKind.CHAT
    assert snapshot.graph == graph
    assert snapshot.limits == SnapshotLimits(
        max_node_executions=100, timeout_seconds=120, max_run_tokens=200_000
    )
    assert snapshot.resources == RESOURCES
    assert snapshot.published_by == PUBLISHER
    assert checker.checked == [True]  # 发布、调试都连使用权一起查
    assert checker.listed == 1


async def test_errors_raise_graph_invalid_with_issues(settings: Settings) -> None:
    checker = StaticChecker([make_issue(IssueCode.MODEL_NOT_USABLE, node_id="agent")], RESOURCES)
    with pytest.raises(AppError) as caught:
        await _compile(graph_with_model(), settings, checker)
    error = caught.value
    assert (error.status_code, error.code) == (400, "GRAPH_INVALID")
    assert [item["code"] for item in error.extensions["issues"]] == ["MODEL_NOT_USABLE"]
    assert checker.listed == 0


async def test_structure_errors_stop_before_resources(settings: Settings) -> None:
    """默认草稿没选模型：结构校验报必填，资源检查不再跑。"""
    checker = StaticChecker(resources=RESOURCES)
    with pytest.raises(AppError) as caught:
        await _compile(default_graph(AgentKind.CHAT), settings, checker)
    issues = caught.value.extensions["issues"]
    assert [(item["code"], item["node_id"]) for item in issues] == [("FIELD_REQUIRED", "agent")]
    assert checker.checked == []


async def test_warnings_do_not_block(settings: Settings) -> None:
    warning = make_issue(IssueCode.SECRET_IN_DSL, node_id="agent")
    assert warning.level == IssueLevel.WARNING
    snapshot = await _compile(graph_with_model(), settings, StaticChecker([warning], RESOURCES))
    assert snapshot.resources == RESOURCES


async def test_limits_above_the_bound_are_rejected(settings: Settings) -> None:
    data = graph_with_model().model_dump(mode="json")
    data["limits"]["max_node_executions"] = 100 * LIMIT_MAX_FACTOR + 1
    with pytest.raises(AppError) as caught:
        await _compile(Graph.model_validate(data), settings, StaticChecker(resources=RESOURCES))
    issues = caught.value.extensions["issues"]
    assert [item["path"] for item in issues] == ["/limits/max_node_executions"]
    data["limits"]["max_node_executions"] = 100 * LIMIT_MAX_FACTOR
    snapshot = await _compile(
        Graph.model_validate(data), settings, StaticChecker(resources=RESOURCES)
    )
    assert snapshot.limits.max_node_executions == 100 * LIMIT_MAX_FACTOR


async def test_stored_snapshot_round_trips(settings: Settings) -> None:
    snapshot = await _compile(graph_with_model(), settings, StaticChecker(resources=RESOURCES))
    stored = snapshot.model_dump(mode="json")
    assert parse_snapshot(stored) == snapshot
    stored["graph"]["dsl_version"] = DSL_VERSION + 1
    with pytest.raises(AppError) as caught:
        parse_snapshot(stored)
    assert caught.value.code == "DSL_VERSION_UNSUPPORTED"


class LockingChecker(StaticChecker):
    """另外按给定的表编 subflows，并记下编了几次。"""

    def __init__(self, subflows: dict[str, str]) -> None:
        super().__init__(resources=RESOURCES)
        self.subflows = subflows
        self.locked = 0

    async def snapshot_subflows(self, graph: Graph) -> dict[str, str]:
        self.locked += 1
        return dict(self.subflows)


async def test_subflows_are_locked_only_with_call_sites(settings: Settings) -> None:
    """第 28.4 节：图里有子流程节点或智能体工具时，快照记下各调用点锁定的目标版本。"""
    target = str(uuid.uuid4())
    tools = [{"agent_id": target, "name": "weekly", "description": ""}]
    locked = {f"agent/{target}": str(uuid.uuid4())}
    checker = LockingChecker(locked)
    snapshot = await _compile(graph_with_model(agent_tools=tools), settings, checker)
    assert (snapshot.subflows, checker.locked) == (locked, 1)
    assert parse_snapshot(snapshot.model_dump(mode="json")).subflows == locked
    plain = LockingChecker(locked)
    assert (await _compile(graph_with_model(), settings, plain)).subflows == {}
    assert plain.locked == 0
