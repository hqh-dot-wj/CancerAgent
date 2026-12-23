"""发布和调试时编译出的快照（docs/design/agent-v1.md 第 12.3、13.4 节）。

快照里只存资源 ID；每次运行开始时按 resources 再查一遍资源和发布人的使用权。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import Field

from app.agent.dsl.graph import Graph
from app.agent.dsl.migrate import migrate_graph
from app.agent.dsl.nodes.agent import AGENT_HARNESS, SKILL_HARNESS, AgentHarness, AgentNode
from app.agent.dsl.nodes.skill import SkillNode
from app.agent.dsl.types import DslModel
from app.agent.enums import AgentKind


class SnapshotHarness(DslModel):
    """图里用到的最新的运行框架版本。每个智能体节点按自己配置里写的版本跑；
    技能节点固定用 agent-loop/2。"""

    agent: AgentHarness = AGENT_HARNESS


class SnapshotLimits(DslModel):
    """图上填的值和平台默认值合并以后的运行上限。"""

    max_node_executions: int
    timeout_seconds: int
    max_run_tokens: int


class SnapshotBindingOperation(DslModel):
    """发布时绑定暴露的一项操作和它的确认策略（M2.3）。"""

    operation: str
    function_name: str
    requires_confirmation: bool


class SnapshotBinding(DslModel):
    """发布时一个工具绑定暴露的操作（M2.3）。"""

    operations: list[SnapshotBindingOperation] = Field(default_factory=list)


class SnapshotResources(DslModel):
    """运行时复查的资源清单，只存 ID。"""

    models: list[str] = Field(default_factory=list)
    routes: list[str] = Field(default_factory=list)
    knowledge_bases: list[str] = Field(default_factory=list)
    bindings: list[str] = Field(default_factory=list)
    http_credentials: list[str] = Field(default_factory=list)
    agents: list[str] = Field(default_factory=list)


class Snapshot(DslModel):
    """不可变的快照。graph 带自己的 dsl_version，读出时和草稿一样先经 migrate 升级。"""

    dsl_version: int = Field(ge=1)
    kind: AgentKind
    graph: Graph
    harness: SnapshotHarness = Field(default_factory=SnapshotHarness)
    limits: SnapshotLimits
    bindings: dict[str, SnapshotBinding] = Field(
        default_factory=dict, description="键是绑定 ID，从 M2.3 起才有内容"
    )
    subflows: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "调用点 → 目标在发布时的当前版本 id，从 M2.4 起。调用点是子流程节点的 id，"
            "或「智能体节点 id/目标智能体 id」（智能体当工具，第 28.4 节）"
        ),
    )
    resources: SnapshotResources = Field(default_factory=SnapshotResources)
    published_by: str = Field(description="发布人的用户 ID；调试运行是调试人")


def snapshot_harness(graph: Graph) -> SnapshotHarness:
    newest = any(
        isinstance(node, SkillNode)
        or (isinstance(node, AgentNode) and node.config.harness == SKILL_HARNESS)
        for node in graph.nodes
    )
    return SnapshotHarness(agent=SKILL_HARNESS if newest else AGENT_HARNESS)


def load_snapshot(raw: Mapping[str, Any]) -> Snapshot:
    """版本里存的快照：graph 先经 migrate 升到当前版本（第 12.5 节）。

    dsl_version 不认识时抛 UnsupportedDslVersionError；接口里要换成 400 的，
    用 app.agent.versions.parse_snapshot。
    """
    graph = Graph.model_validate(migrate_graph(raw.get("graph") or {}))
    return Snapshot.model_validate({**raw, "graph": graph})
