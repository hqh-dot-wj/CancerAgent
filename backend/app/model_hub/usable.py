"""带 action=use 的模型、路由列表（docs/design/agent-v1.md 第 18.4 节）。

可见范围由 IAM 的 VisibleScope 拼进查询，只留当前登录人有 use 的行：本人、所在部门（含上级）
或全员被授了「使用」；持有 model.manage 的人和超级管理员整类可见。模型、路由都没有所有者。
排序和管理列表一致：模型按新建时间，路由按别名。
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, SQLColumnExpression, and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.iam.permissions import ResourceType
from app.iam.visibility import VisibleScope
from app.model_hub.domain import ModelCategory, ModelTier, ResourceStatus
from app.model_hub.schemas.usable import UsableModelOut, UsableRouteOut
from app.model_hub.tables import ModelRouteTable, ModelTable
from app.model_hub.targets import parse_capabilities

__all__ = ["list_usable_models", "list_usable_routes"]

_ENABLED = ResourceStatus.ENABLED.value


def _visible(scope: VisibleScope, id_column: SQLColumnExpression[str]) -> ColumnElement[bool]:
    return scope.condition(ResourceType.MODEL, id_column=id_column, owner_column=None)


async def list_usable_models(
    session: AsyncSession, scope: VisibleScope, *, category: ModelCategory | None = None
) -> list[UsableModelOut]:
    model = ModelTable
    stmt = select(model).where(_visible(scope, model.id)).order_by(model.created_at, model.id)
    if category is not None:
        stmt = stmt.where(model.category == category.value)
    rows = (await session.execute(stmt)).scalars().all()
    return [
        UsableModelOut(
            id=row.id,
            category=ModelCategory(row.category),
            model_name=row.model_name,
            display_name=row.display_name,
            tier=ModelTier(row.tier),
            capabilities=sorted(parse_capabilities(row.capabilities)),
            max_context_tokens=row.max_context_tokens,
            max_output_tokens=row.max_output_tokens,
            vision_upgrade_model_id=row.vision_upgrade_model_id,
            status=ResourceStatus(row.status),
        )
        for row in rows
    ]


async def list_usable_routes(session: AsyncSession, scope: VisibleScope) -> list[UsableRouteOut]:
    """一条 JOIN 取主模型的类别、能力和状态：主模型对当前登录人不可见也不影响。"""
    route, primary = ModelRouteTable, ModelTable
    stmt = (
        select(
            route.id,
            route.alias,
            route.description,
            route.primary_model_id,
            primary.category,
            primary.capabilities,
            and_(route.status == _ENABLED, primary.status == _ENABLED).label("enabled"),
        )
        .join(primary, primary.id == route.primary_model_id)
        .where(_visible(scope, route.id))
        .order_by(route.alias)
    )
    rows = (await session.execute(stmt)).all()
    return [
        UsableRouteOut(
            id=row.id,
            alias=row.alias,
            description=row.description,
            primary_model_id=row.primary_model_id,
            category=ModelCategory(row.category),
            capabilities=sorted(parse_capabilities(row.capabilities)),
            status=ResourceStatus.ENABLED if row.enabled else ResourceStatus.DISABLED,
        )
        for row in rows
    ]
