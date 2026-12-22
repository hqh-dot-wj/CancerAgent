"""智能体对工具绑定、HTTP 凭据的引用（docs/design/toolhub-v1.md 7.3）。

toolhub 删除绑定、从绑定里去掉操作、删除 HTTP 凭据、删除或停用工具前查这里，工具详情的「引用」
页签也用。只查未删除智能体的当前版本：草稿里的引用不拦删除，发布校验会报 TOOL_BINDING_NOT_FOUND。

- 绑定取快照的 resources.bindings，HTTP 凭据取 resources.http_credentials（编快照时记下的 ID）；
- 绑定被工具节点用到时，operations 是这些工具节点选的操作，按图里的顺序去重，取自快照的图；
  只被智能体节点整体使用时为 None。两种都有时也给出工具节点的操作：智能体节点用不到的操作
  被去掉时模型只是少一个函数，不算失败（agent-v1.md 13.4），拦不拦去掉操作只看工具节点；
- 一类引用一条查询（JSONB 的 ?|），查询为空时不查库，不在循环里查库；
- agent_names 给工具详情的引用页签取名字：只含未删除的智能体，一条查询。

读快照的原始 JSON，不解析结构：坏数据也不抛错，引用宁多勿少。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from sqlalchemy import Text, literal, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.dsl import NodeType
from app.agent.enums import AgentStatus
from app.agent.repo import parse_uuid
from app.agent.tables import AgentTable, AgentVersionTable
from app.toolhub.service import ToolhubReference, ToolhubReferenceRegistry

__all__ = [
    "BINDING_KIND",
    "CREDENTIAL_KIND",
    "AgentToolhubReferences",
    "binding_operations",
    "register_agent_toolhub_references",
]

type ReferenceKind = Literal["binding", "http_credential"]

BINDING_KIND: Final = "binding"
CREDENTIAL_KIND: Final = "http_credential"
_RESOURCES = "resources"
_BINDINGS = "bindings"
_CREDENTIALS = "http_credentials"
_GRAPH = "graph"
_ACTIVE = AgentStatus.ACTIVE.value
_TOOL = NodeType.TOOL.value


@dataclass(frozen=True, slots=True)
class _Current:
    """一个智能体的当前版本：listed 是快照里记的那一类 ID，graph 只在查绑定时取。"""

    agent_id: uuid.UUID
    agent_name: str
    version_id: uuid.UUID
    version: int
    listed: Sequence[Any]
    graph: Mapping[str, Any] | None


def _strings(values: Iterable[str]) -> list[str]:
    return sorted({value for value in values if value})


def _tool_operation(node: object, binding_id: str) -> str | None:
    """工具节点对这个绑定选的操作；不是工具节点、绑定不对、没选操作时为 None。"""
    if not isinstance(node, Mapping) or node.get("type") != _TOOL:
        return None
    config = node.get("config")
    if not isinstance(config, Mapping) or config.get("binding_id") != binding_id:
        return None
    operation = config.get("operation")
    return operation if isinstance(operation, str) and operation else None


def binding_operations(graph: Mapping[str, Any] | None, binding_id: str) -> tuple[str, ...] | None:
    """图里工具节点对这个绑定选的操作，按出现顺序去重；没有工具节点用它时为 None。"""
    nodes = graph.get("nodes") if isinstance(graph, Mapping) else None
    if not isinstance(nodes, list):
        return None
    picked = (_tool_operation(node, binding_id) for node in nodes)
    found = tuple(dict.fromkeys(operation for operation in picked if operation is not None))
    return found or None


async def _current_versions(
    session: AsyncSession, field: str, ids: Sequence[str], *, with_graph: bool
) -> list[_Current]:
    """当前版本的快照里 resources.<field> 含有 ids 之一的、未删除的智能体，按智能体 id 排。"""
    agent, version = AgentTable, AgentVersionTable
    listed = version.snapshot[_RESOURCES][field]
    graph = version.snapshot[_GRAPH] if with_graph else literal(None)
    stmt = (
        select(
            agent.id,
            agent.name,
            version.id.label("version_id"),
            version.version,
            listed.label("listed"),
            graph.label("graph"),
        )
        .join(version, version.id == agent.current_version_id)
        .where(agent.status == _ACTIVE, listed.has_any(literal(list(ids), ARRAY(Text))))
        .order_by(agent.id)
    )
    rows = (await session.execute(stmt)).all()
    return [
        _Current(row.id, row.name, row.version_id, row.version, row.listed or [], row.graph)
        for row in rows
    ]


def _reference(current: _Current, target: str, kind: ReferenceKind) -> ToolhubReference:
    operations = binding_operations(current.graph, target) if kind == BINDING_KIND else None
    return ToolhubReference(
        kind=kind,
        target_id=target,
        agent_id=str(current.agent_id),
        agent_name=current.agent_name,
        agent_version_id=str(current.version_id),
        version=current.version,
        operations=operations,
    )


def _references(
    currents: Iterable[_Current], wanted: Sequence[str], kind: ReferenceKind
) -> list[ToolhubReference]:
    found: list[ToolhubReference] = []
    for current in currents:
        listed = set(current.listed)
        found.extend(_reference(current, target, kind) for target in wanted if target in listed)
    return found


class AgentToolhubReferences:
    """ToolhubReferenceSource 的实现，create_app 里登记到 app.state.toolhub_references。"""

    async def find_references(
        self,
        session: AsyncSession,
        *,
        binding_ids: Sequence[str] = (),
        credential_ids: Sequence[str] = (),
    ) -> list[ToolhubReference]:
        """先绑定、后凭据，各按智能体 id、再按目标 ID 排；一个智能体引用了几个目标就有几条。"""
        bindings, credentials = _strings(binding_ids), _strings(credential_ids)
        found: list[ToolhubReference] = []
        if bindings:
            rows = await _current_versions(session, _BINDINGS, bindings, with_graph=True)
            found.extend(_references(rows, bindings, BINDING_KIND))
        if credentials:
            rows = await _current_versions(session, _CREDENTIALS, credentials, with_graph=False)
            found.extend(_references(rows, credentials, CREDENTIAL_KIND))
        return found

    async def agent_names(self, session: AsyncSession, agent_ids: Sequence[str]) -> dict[str, str]:
        """智能体 ID → 名称，只含没删除的；不是合法 UUID 的 ID 当作不存在。"""
        parsed = {agent_id for agent_id in map(parse_uuid, agent_ids) if agent_id is not None}
        if not parsed:
            return {}
        stmt = select(AgentTable.id, AgentTable.name).where(
            AgentTable.id.in_(parsed), AgentTable.status == _ACTIVE
        )
        rows = (await session.execute(stmt)).all()
        return {str(row.id): row.name for row in rows}


def register_agent_toolhub_references(registry: ToolhubReferenceRegistry) -> None:
    registry.register(AgentToolhubReferences())
