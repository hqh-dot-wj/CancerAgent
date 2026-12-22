"""子流程、智能体工具的目标从哪里来（docs/design/agent-v1.md 第 13.3、28.4 节）。

AgentLookup 按批取目标智能体和版本，每个方法一次查询；SqlAgentLookup 是线上的实现，
单元测试换成替身。键一律是规范的小写 UUID（canonical_id）：配置里的 id 可能大小写不同。

- agents：未删除的智能体和它们的当前版本（资源校验、编快照）；
- versions：按版本 id 取版本，只取未删除的智能体的（回滚时锁定的版本、调用链的第二层）；
- version_agents：版本 → 智能体，不管删没删（调用链的第三层只判环，复查只看版本在不在）；
- refs：未删除的智能体的资源引用，不取版本（运行时复查查使用权）。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import repo
from app.agent.dsl import Snapshot
from app.agent.dsl.snapshot import load_snapshot
from app.agent.io_schema import AgentIo, version_io
from app.agent.repo import AgentHead
from app.agent.tables import AgentVersionTable
from app.iam.permissions import ResourceType
from app.iam.resources import ResourceRef

__all__ = [
    "AgentLookup",
    "CallTarget",
    "SqlAgentLookup",
    "TargetAgent",
    "canonical_id",
]


def canonical_id(raw: str) -> str:
    """UUID 的规范写法（小写、带连字符）；不是合法 UUID 的原样返回，查不到就是不存在。"""
    parsed = repo.parse_uuid(raw)
    return raw if parsed is None else str(parsed)


@dataclass(frozen=True, slots=True)
class CallTarget:
    """目标的一个版本：输入输出，以及判断能否暂停、展开调用链要的快照（graph 已升级）。"""

    io: AgentIo
    snapshot: Snapshot


@dataclass(frozen=True, slots=True)
class TargetAgent:
    """一个目标智能体：查授权用的资源引用，和它的当前版本（没发布过为 None）。"""

    ref: ResourceRef
    current: CallTarget | None


class AgentLookup(Protocol):
    async def agents(self, agent_ids: Collection[str]) -> dict[str, TargetAgent]: ...

    async def versions(self, version_ids: Collection[str]) -> dict[str, CallTarget]: ...

    async def version_agents(self, version_ids: Collection[str]) -> dict[str, str]: ...

    async def refs(self, agent_ids: Collection[str]) -> dict[str, ResourceRef]: ...


def _uuids(raw_ids: Collection[str]) -> set[uuid.UUID]:
    parsed = (repo.parse_uuid(raw) for raw in raw_ids)
    return {item for item in parsed if item is not None}


def _ref(head: AgentHead) -> ResourceRef:
    return ResourceRef(ResourceType.AGENT, str(head.id), owner_id=head.owner_id, name=head.name)


def _call_target(head: AgentHead, version: AgentVersionTable) -> CallTarget:
    snapshot = load_snapshot(version.snapshot)
    return CallTarget(io=version_io(head, str(version.id), snapshot), snapshot=snapshot)


def _target(head: AgentHead, version: AgentVersionTable | None) -> TargetAgent:
    current = None if version is None else _call_target(head, version)
    return TargetAgent(ref=_ref(head), current=current)


class SqlAgentLookup:
    """经 app.agent.repo 查；和请求、复查用同一个数据库会话。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def agents(self, agent_ids: Collection[str]) -> dict[str, TargetAgent]:
        rows = await repo.get_agents_with_current(self._session, _uuids(agent_ids))
        return {str(key): _target(head, version) for key, (head, version) in rows.items()}

    async def versions(self, version_ids: Collection[str]) -> dict[str, CallTarget]:
        rows = await repo.get_versions_of_active_agents(self._session, _uuids(version_ids))
        return {str(key): _call_target(head, version) for key, (version, head) in rows.items()}

    async def version_agents(self, version_ids: Collection[str]) -> dict[str, str]:
        rows = await repo.get_version_agent_ids(self._session, _uuids(version_ids))
        return {str(key): str(agent_id) for key, agent_id in rows.items()}

    async def refs(self, agent_ids: Collection[str]) -> dict[str, ResourceRef]:
        heads = await repo.get_agent_heads(self._session, _uuids(agent_ids))
        return {str(key): _ref(head) for key, head in heads.items()}
