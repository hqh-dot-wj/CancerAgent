"""模型和路由的 IAM 解析器、新建时的默认授权（真实 PostgreSQL，agent-v1.md 第 18.2、18.3 节）。

- 解析器按 ID 前缀分表：mdl_ 查模型（名称取显示名），mrt_ 查路由（名称取别名）；停用的照样返回；
  前缀不认识的、查不到的返回 None；无所有者，转移是空操作。
- 新建模型、路由时在同一事务里授给全员「使用」，新建审计的摘要里记 default_grant；
  新建回滚时授权一起回滚；没有审计会话（内存装配）时不写。
- 删除模型、路由时在同一事务里删掉它的全部授权行，删除审计的摘要里记 grants_removed；
  删除回滚时授权行还在；别的模型的授权不动。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.iam.permissions import EVERYONE, ResourceType, Subject, SubjectType
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRef, ResourceRegistry
from app.iam.tables import ResourceGrantTable
from app.model_hub.admin.management import Actor, ModelHubManagement
from app.model_hub.resources import ModelResolver, register_model_resources
from app.model_hub.service import build_db_model_hub_service
from tests.helpers.model_hub_seed import (
    CIPHER,
    SEED_ACTOR,
    disable,
    grant_use,
    seed_model,
    seed_provider,
    seed_route,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

DEFAULT_GRANT = {"subject_type": "everyone", "subject_id": "*", "level": 2}
ACTOR = Actor(SEED_ACTOR)


async def _grants(factory: Factory, resource_id: str) -> list[tuple[str, str, int, str | None]]:
    async with factory() as session:
        stmt = select(ResourceGrantTable).where(
            ResourceGrantTable.resource_type == ResourceType.MODEL.value,
            ResourceGrantTable.resource_id == resource_id,
        )
        rows = (await session.execute(stmt)).scalars().all()
    return [(row.subject_type, row.subject_id, row.level, row.granted_by) for row in rows]


async def _create_summary(factory: Factory, action: str, resource_id: str) -> dict[str, object]:
    async with factory() as session:
        stmt = select(AuditLogTable).where(
            AuditLogTable.action == action, AuditLogTable.resource_id == resource_id
        )
        row = (await session.execute(stmt)).scalar_one()
    return dict(row.summary or {})


async def test_resolver_by_prefix(pg_session_factory: Factory) -> None:
    async with pg_session_factory() as session:
        provider_id = await seed_provider(session)
        model_id = await seed_model(session, provider_id, "千问")
        off_id = await seed_model(session, provider_id, "停用的")
        route_id = await seed_route(session, "@chat", model_id)
        await disable(session, off_id)
        await session.commit()

    async with pg_session_factory() as session:
        resolver = ResourceRegistry()
        register_model_resources(resolver)
        bound = resolver.bind(session).resolver(ResourceType.MODEL)
        assert isinstance(bound, ModelResolver)
        assert await bound.get_resource(model_id) == ResourceRef(
            ResourceType.MODEL, model_id, owner_id=None, name="千问"
        )
        assert await bound.get_resource(route_id) == ResourceRef(
            ResourceType.MODEL, route_id, owner_id=None, name="@chat"
        )
        off = await bound.get_resource(off_id)
        assert off is not None
        assert off.name == "停用的"
        for unknown in ("mdl_missing", "mrt_missing", "@chat", "tool_x", model_id[4:], ""):
            assert await bound.get_resource(unknown) is None, unknown
        assert await bound.count_owned(SEED_ACTOR) == 0
        assert await bound.transfer_all_owned(SEED_ACTOR, "usr_other") == []
        await bound.transfer_owner(model_id, "usr_other")
        assert (await bound.get_resource(model_id)) == ResourceRef(
            ResourceType.MODEL, model_id, owner_id=None, name="千问"
        )


async def test_new_model_and_route_grant_everyone_use(pg_session_factory: Factory) -> None:
    async with pg_session_factory() as session:
        provider_id = await seed_provider(session)
        model_id = await seed_model(session, provider_id, "千问")
        route_id = await seed_route(session, "@chat", model_id)
        await session.commit()

    for resource_id in (model_id, route_id):
        assert await _grants(pg_session_factory, resource_id) == [("everyone", "*", 2, SEED_ACTOR)]
    model_summary = await _create_summary(pg_session_factory, "model_hub.model.create", model_id)
    route_summary = await _create_summary(pg_session_factory, "model_hub.route.create", route_id)
    assert model_summary["default_grant"] == DEFAULT_GRANT
    assert route_summary["default_grant"] == DEFAULT_GRANT

    # 授权行就是 IAM 判定用的那张表：没有任何权限码的人也能用
    async with pg_session_factory() as session:
        levels = await SqlAlchemyIamStore(session).list_max_grant_levels(
            ResourceType.MODEL, [model_id, route_id], (EVERYONE,)
        )
    assert set(levels) == {model_id, route_id}


async def test_default_grant_rolls_back_with_creation(pg_session_factory: Factory) -> None:
    async with pg_session_factory() as session:
        provider_id = await seed_provider(session)
        await session.commit()
    async with pg_session_factory() as session:
        model_id = await seed_model(session, provider_id, "回滚的")
        await session.rollback()
    assert await _grants(pg_session_factory, model_id) == []


async def test_no_grant_without_database_session(pg_session_factory: Factory) -> None:
    async with pg_session_factory() as session:
        provider_id = await seed_provider(session)
        model_id = await seed_model(session, provider_id, "内存装配", audited=False)
        await session.commit()
    assert await _grants(pg_session_factory, model_id) == []


def _management(session: AsyncSession) -> ModelHubManagement:
    """和生产同一装配：管理面的写库、审计、授权都在这个会话里。"""
    return build_db_model_hub_service(db_session=session, cipher=CIPHER).management


async def test_deleting_model_and_route_removes_their_grants(pg_session_factory: Factory) -> None:
    async with pg_session_factory() as session:
        provider_id = await seed_provider(session)
        lonely = await seed_model(session, provider_id, "单独")
        primary = await seed_model(session, provider_id, "主模型")
        route_id = await seed_route(session, "@chat", primary)
        await grant_use(session, lonely, Subject(SubjectType.USER, "usr_alice"))
        await session.commit()

    async with pg_session_factory() as session:
        await _management(session).delete_model(lonely, actor=ACTOR)
        await session.rollback()
    assert len(await _grants(pg_session_factory, lonely)) == 2

    async with pg_session_factory() as session:
        management = _management(session)
        await management.delete_model(lonely, actor=ACTOR)
        await management.delete_route(route_id, actor=ACTOR)
        await session.commit()

    assert await _grants(pg_session_factory, lonely) == []
    assert await _grants(pg_session_factory, route_id) == []
    assert await _grants(pg_session_factory, primary) == [("everyone", "*", 2, SEED_ACTOR)]
    model_summary = await _create_summary(pg_session_factory, "model_hub.model.delete", lonely)
    route_summary = await _create_summary(pg_session_factory, "model_hub.route.delete", route_id)
    assert (model_summary["grants_removed"], route_summary["grants_removed"]) == (2, 1)
