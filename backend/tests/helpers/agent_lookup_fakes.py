"""子流程校验用的 AgentLookup 替身（docs/design/agent-v1.md 第 28.4 节，R5b）。

按智能体登记目标和它的版本，不连数据库；输入输出用真实的 io_schema.version_io 推导，
所以替身和线上的推导是同一套规则。calls 记下每次批量查询（方法名, 查了哪些 id），
断言「每层一次批量查询」用。

    lookup = FakeAgentLookup()
    target = lookup.add_agent(kind=AgentKind.TASK, owner_id="u_owner")
    version = lookup.publish(target, task_graph)
    checker = ResourceChecker(NO_SESSION, ..., agent_id=SELF_ID, agents=lookup)
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

from app.agent.dsl import Graph, Snapshot, SnapshotBinding
from app.agent.enums import AgentKind
from app.agent.io_schema import version_io
from app.agent.repo import AgentHead
from app.agent.validation.agent_targets import CallTarget, TargetAgent
from app.iam.permissions import ResourceType
from app.iam.resources import ResourceRef
from tests.helpers.agent_seed import make_snapshot


@dataclass
class _Version:
    agent_id: str
    snapshot: Snapshot


@dataclass
class FakeAgentLookup:
    heads: dict[str, AgentHead] = field(default_factory=dict)
    deleted: set[str] = field(default_factory=set)
    stored: dict[str, _Version] = field(default_factory=dict)
    calls: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)

    def add_agent(
        self,
        *,
        kind: AgentKind = AgentKind.TASK,
        owner_id: str = "u_owner",
        name: str = "目标",
        description: str = "",
        agent_id: str | None = None,
    ) -> str:
        """登记一个没发布过的智能体，返回它的 id（规范写法）。"""
        key = agent_id or str(uuid.uuid4())
        self.heads[key] = AgentHead(
            id=uuid.UUID(key),
            name=name,
            description=description,
            kind=kind.value,
            owner_id=owner_id,
            current_version_id=None,
        )
        return key

    def publish(
        self,
        agent_id: str,
        graph: Graph,
        *,
        subflows: Mapping[str, str] | None = None,
        bindings: Mapping[str, SnapshotBinding] | None = None,
        current: bool = True,
    ) -> str:
        """给智能体加一个版本（快照里带上 subflows、bindings），返回版本 id；current 为真时切换。"""
        version_id = str(uuid.uuid4())
        head = self.heads[agent_id]
        snapshot = make_snapshot(graph, published_by=head.owner_id).model_copy(
            update={"subflows": dict(subflows or {}), "bindings": dict(bindings or {})}
        )
        self.stored[version_id] = _Version(agent_id, snapshot)
        if current:
            self.heads[agent_id] = AgentHead(
                id=head.id,
                name=head.name,
                description=head.description,
                kind=head.kind,
                owner_id=head.owner_id,
                current_version_id=uuid.UUID(version_id),
            )
        return version_id

    def delete(self, agent_id: str) -> None:
        self.deleted.add(agent_id)

    def _active(self, agent_id: str) -> AgentHead | None:
        return None if agent_id in self.deleted else self.heads.get(agent_id)

    def target(self, version_id: str) -> CallTarget:
        """登记过的版本，和 versions() 返回的一样（不管智能体删没删）。"""
        stored = self.stored[version_id]
        head = self.heads[stored.agent_id]
        return CallTarget(
            io=version_io(head, version_id, stored.snapshot), snapshot=stored.snapshot
        )

    def _ref(self, head: AgentHead) -> ResourceRef:
        return ResourceRef(ResourceType.AGENT, str(head.id), owner_id=head.owner_id, name=head.name)

    def _record(self, method: str, ids: Collection[str]) -> None:
        self.calls.append((method, tuple(ids)))

    async def agents(self, agent_ids: Collection[str]) -> dict[str, TargetAgent]:
        self._record("agents", agent_ids)
        found: dict[str, TargetAgent] = {}
        for agent_id in agent_ids:
            head = self._active(agent_id)
            if head is None:
                continue
            current = head.current_version_id
            target = None if current is None else self.target(str(current))
            found[agent_id] = TargetAgent(ref=self._ref(head), current=target)
        return found

    async def versions(self, version_ids: Collection[str]) -> dict[str, CallTarget]:
        self._record("versions", version_ids)
        return {
            version_id: self.target(version_id)
            for version_id in version_ids
            if version_id in self.stored and self._active(self.stored[version_id].agent_id)
        }

    async def version_agents(self, version_ids: Collection[str]) -> dict[str, str]:
        self._record("version_agents", version_ids)
        return {key: self.stored[key].agent_id for key in version_ids if key in self.stored}

    async def refs(self, agent_ids: Collection[str]) -> dict[str, ResourceRef]:
        self._record("refs", agent_ids)
        heads = {key: self._active(key) for key in agent_ids}
        return {key: self._ref(head) for key, head in heads.items() if head is not None}

    def methods(self) -> list[str]:
        """查过的方法，按先后。"""
        return [method for method, _ in self.calls]
