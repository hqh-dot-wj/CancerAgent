"""智能体对模型、路由的引用（docs/design/agent-v1.md 第 11.2 节，model-hub-v2.md 第 6.8 节）。

模型中心删除、停用模型或路由前查这里。查两处：未删除智能体的草稿，以及它们的当前版本。
历史版本不算：回滚时会按发布人的权限重新查资源，引用的模型删了就回滚不了。
图里算引用的：节点选的模型、备用模型，以及检索参数里另选的重排模型、查询改写模型。

用调用方的会话查（和删除同一事务）：先用 JSONB 包含查询筛出引用了任一目标的图（草稿、当前版本
各一条查询），再在内存里逐个节点对出具体是哪个目标。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import repo
from app.model_hub.service import (
    ExternalReference,
    ModelReferenceRegistry,
    ReferenceKind,
    ReferenceQuery,
)

__all__ = [
    "AGENT_DESCRIBE_KIND",
    "AgentModelReferences",
    "graph_targets",
    "register_agent_model_references",
]

AGENT_DESCRIBE_KIND = "agent"
DRAFT_FIELD = "draft"
CURRENT_VERSION_FIELD = "current_version"
# RetrievalOptions 里另选模型的两个字段：智能体节点在 knowledge.options，知识检索节点在 options
RETRIEVAL_MODEL_FIELDS = ("rerank_model_or_route", "query_model_or_route")


def _option_targets(options: object) -> list[str]:
    if not isinstance(options, Mapping):
        return []
    values = [options.get(field) for field in RETRIEVAL_MODEL_FIELDS]
    return [value for value in values if isinstance(value, str)]


def _node_targets(node: Mapping[str, Any]) -> list[str]:
    """不看节点类型：引用宁多勿少，漏报会让被引用的模型被删掉。"""
    config = node.get("config")
    if not isinstance(config, Mapping):
        return []
    found: list[str] = []
    model = config.get("model")
    if isinstance(model, Mapping) and isinstance(model.get("model_or_route"), str):
        found.append(model["model_or_route"])
    fallbacks = config.get("fallback_models")
    if isinstance(fallbacks, list):
        found.extend(item for item in fallbacks if isinstance(item, str))
    found.extend(_option_targets(config.get("options")))
    knowledge = config.get("knowledge")
    if isinstance(knowledge, Mapping):
        found.extend(_option_targets(knowledge.get("options")))
    return found


def graph_targets(graph: Mapping[str, Any]) -> set[str]:
    """图里各节点引用的模型 ID 或路由别名；读原始 JSON、不解析结构，坏图也不抛错。"""
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        return set()
    return {target for node in nodes if isinstance(node, Mapping) for target in _node_targets(node)}


def _references(
    rows: Iterable[tuple[uuid.UUID, str, Mapping[str, Any]]],
    wanted: Collection[str],
    field: str,
) -> list[ExternalReference]:
    found: list[ExternalReference] = []
    for agent_id, name, graph in rows:
        hits = sorted(graph_targets(graph) & set(wanted))
        found.extend(
            ExternalReference(
                kind=ReferenceKind.AGENT,
                id=str(agent_id),
                label=name,
                field=field,
                target=target,
            )
            for target in hits
        )
    return found


class AgentModelReferences:
    async def find_references(
        self, session: AsyncSession, query: ReferenceQuery
    ) -> list[ExternalReference]:
        """只认模型 id 和路由别名；向量空间和智能体无关。"""
        targets = sorted({*query.model_ids, *query.route_aliases})
        if not targets:
            return []
        drafts = await repo.find_drafts_referencing(session, targets)
        currents = await repo.find_current_versions_referencing(session, targets)
        return [
            *_references(drafts, targets, DRAFT_FIELD),
            *_references(currents, targets, CURRENT_VERSION_FIELD),
        ]

    async def describe(
        self, session: AsyncSession, kind: str, ids: Sequence[str]
    ) -> dict[str, str]:
        """用量分组的名称：kind="agent" 时返回 {agent_id: 名称}，已删除的也给名称。"""
        if kind != AGENT_DESCRIBE_KIND:
            return {}
        parsed = [agent_id for agent_id in map(repo.parse_uuid, ids) if agent_id is not None]
        if not parsed:
            return {}
        names = await repo.get_agent_names(session, parsed)
        return {str(agent_id): name for agent_id, name in names.items()}


def register_agent_model_references(registry: ModelReferenceRegistry) -> None:
    registry.register(AgentModelReferences())
