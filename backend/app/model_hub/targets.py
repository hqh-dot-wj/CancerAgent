"""按 model_or_route 批量描述模型和路由（docs/design/agent-v1.md 第 13.3 节）。

智能体发布、调试时的资源检查和运行时复查都用它：一次批量查询，不逐个查。
和 domain 一样是对外公开的模块，别的模块直接从这里 import。

目标的写法和网关一致：@ 开头的是路由别名，其余按模型 id 查；路由的 id（mrt_）不是合法目标。
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import CompoundSelect, Select, and_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.model_hub.domain import ModelCapability, ModelCategory, ResourceStatus
from app.model_hub.routing.capabilities import ROUTE_PREFIX
from app.model_hub.tables import ModelRouteTable, ModelTable

__all__ = ["TargetDescription", "describe_targets", "parse_capabilities"]

_ENABLED = ResourceStatus.ENABLED.value
_KNOWN_CAPABILITIES = frozenset(capability.value for capability in ModelCapability)
# 两类目标的输出列都是 (target, resource_id, name, category, enabled, capabilities)，才能 UNION ALL
type _Rows = Select[str, str, str, str, bool, list[str]]
type _Statement = _Rows | CompoundSelect[str, str, str, str, bool, list[str]]


@dataclass(frozen=True, slots=True)
class TargetDescription:
    """一个 model_or_route 的描述。

    resource_id 是 IAM 的资源 ID（模型和路由的 resource_type 都是 model），查使用权用它；
    路由的 category、capabilities 取主模型的；模型或路由停用、路由的主模型停用，enabled 都为 False。
    """

    target: str
    kind: Literal["model", "route"]
    resource_id: str
    name: str
    category: ModelCategory
    enabled: bool
    capabilities: frozenset[ModelCapability]


def parse_capabilities(raw: Collection[str] | None) -> frozenset[ModelCapability]:
    """库里的能力列表转成枚举；不认识的值（旧版本写入的）忽略，和目录快照的读法一致。"""
    return frozenset(ModelCapability(value) for value in raw or () if value in _KNOWN_CAPABILITIES)


def _model_rows(model_ids: list[str]) -> _Rows:
    model = ModelTable
    return select(
        model.id.label("target"),
        model.id.label("resource_id"),
        model.display_name.label("name"),
        model.category.label("category"),
        (model.status == _ENABLED).label("enabled"),
        model.capabilities.label("capabilities"),
    ).where(model.id.in_(model_ids))


def _route_rows(aliases: list[str]) -> _Rows:
    route, primary = ModelRouteTable, ModelTable
    return (
        select(
            route.alias.label("target"),
            route.id.label("resource_id"),
            route.alias.label("name"),
            primary.category.label("category"),
            and_(route.status == _ENABLED, primary.status == _ENABLED).label("enabled"),
            primary.capabilities.label("capabilities"),
        )
        .join(primary, primary.id == route.primary_model_id)
        .where(route.alias.in_(aliases))
    )


def _statement(model_ids: list[str], aliases: list[str]) -> _Statement:
    """两类目标拼成一条 UNION ALL；只有一类时就查那一类。"""
    parts = [
        *([_model_rows(model_ids)] if model_ids else []),
        *([_route_rows(aliases)] if aliases else []),
    ]
    return parts[0] if len(parts) == 1 else union_all(*parts)


async def describe_targets(
    session: AsyncSession, targets: Collection[str]
) -> dict[str, TargetDescription]:
    """键是传入的原文；不存在的不出现在结果里。"""
    wanted = [target for target in dict.fromkeys(targets) if target]
    aliases = [target for target in wanted if target.startswith(ROUTE_PREFIX)]
    model_ids = [target for target in wanted if not target.startswith(ROUTE_PREFIX)]
    if not wanted:
        return {}
    rows = (await session.execute(_statement(model_ids, aliases))).all()
    return {
        row.target: TargetDescription(
            target=row.target,
            kind="route" if row.target.startswith(ROUTE_PREFIX) else "model",
            resource_id=row.resource_id,
            name=row.name,
            category=ModelCategory(row.category),
            enabled=bool(row.enabled),
            capabilities=parse_capabilities(row.capabilities),
        )
        for row in rows
    }
