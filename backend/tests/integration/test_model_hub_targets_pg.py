"""describe_targets（真实 PostgreSQL）：模型和路由别名一条语句查完；路由取主模型的类别和能力，
模型停用、路由停用、路由的主模型停用都算未启用；查不到的、路由 id 当目标的不出现在结果里。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import event, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.model_hub.domain import ModelCapability, ModelCategory
from app.model_hub.tables import ModelTable
from app.model_hub.targets import TargetDescription, describe_targets
from tests.helpers.model_hub_seed import disable, seed_model, seed_provider, seed_route

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

VISION = frozenset({ModelCapability.TEXT, ModelCapability.VISION})


@contextmanager
def recorded_statements(engine: AsyncEngine) -> Iterator[list[str]]:
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


async def _catalog(factory: Factory) -> dict[str, str]:
    async with factory() as session:
        provider_id = await seed_provider(session)
        llm = await seed_model(session, provider_id, "千问", capabilities=VISION)
        rerank = await seed_model(session, provider_id, "重排", category=ModelCategory.RERANK)
        route = await seed_route(session, "@chat", llm)
        await session.commit()
    return {"llm": llm, "rerank": rerank, "route": route}


async def test_models_and_aliases_in_one_statement(
    pg_session_factory: Factory, pg_engine: AsyncEngine
) -> None:
    ids = await _catalog(pg_session_factory)
    targets = [ids["llm"], "@chat", ids["rerank"], ids["llm"], "mdl_missing", "@missing", ""]

    async with pg_session_factory() as session:
        with recorded_statements(pg_engine) as statements:
            found = await describe_targets(session, targets)

    assert len(statements) == 1
    assert set(found) == {ids["llm"], "@chat", ids["rerank"]}
    assert found["@chat"] == TargetDescription(
        target="@chat",
        kind="route",
        resource_id=ids["route"],
        name="@chat",
        category=ModelCategory.LLM,
        enabled=True,
        capabilities=VISION,
    )
    assert found[ids["llm"]] == TargetDescription(
        target=ids["llm"],
        kind="model",
        resource_id=ids["llm"],
        name="千问",
        category=ModelCategory.LLM,
        enabled=True,
        capabilities=VISION,
    )
    assert (found[ids["rerank"]].category, found[ids["rerank"]].capabilities) == (
        ModelCategory.RERANK,
        frozenset(),
    )


async def test_only_one_kind_and_empty_input(
    pg_session_factory: Factory, pg_engine: AsyncEngine
) -> None:
    ids = await _catalog(pg_session_factory)
    async with pg_session_factory() as session:
        assert set(await describe_targets(session, ["@chat"])) == {"@chat"}
        assert set(await describe_targets(session, [ids["rerank"]])) == {ids["rerank"]}
        # 路由的 id 不是合法目标（网关只认别名），按查不到处理
        assert await describe_targets(session, [ids["route"]]) == {}
        with recorded_statements(pg_engine) as statements:
            assert await describe_targets(session, []) == {}
            assert await describe_targets(session, [""]) == {}
    assert statements == []


async def test_disabled_model_route_and_route_primary(pg_session_factory: Factory) -> None:
    ids = await _catalog(pg_session_factory)
    async with pg_session_factory() as session:
        provider_id = await seed_provider(session, "备用供应商")
        spare = await seed_model(session, provider_id, "备用")
        await seed_route(session, "@spare", spare)
        await disable(session, ids["llm"])
        await disable(session, ids["rerank"])
        spare_route = await seed_route(session, "@spare-off", spare)
        await disable(session, spare_route)
        await session.commit()

    async with pg_session_factory() as session:
        found = await describe_targets(
            session, [ids["llm"], ids["rerank"], "@chat", "@spare", "@spare-off"]
        )
    enabled = {target: item.enabled for target, item in found.items()}
    assert enabled == {
        ids["llm"]: False,
        ids["rerank"]: False,
        "@chat": False,  # 路由本身启用，主模型停用
        "@spare": True,
        "@spare-off": False,
    }
    # 停用的照样描述：类别、能力仍取主模型的
    assert (found["@chat"].category, found["@chat"].capabilities) == (ModelCategory.LLM, VISION)


async def test_unknown_capability_values_are_ignored(pg_session_factory: Factory) -> None:
    ids = await _catalog(pg_session_factory)
    async with pg_session_factory() as session:
        await session.execute(
            update(ModelTable)
            .where(ModelTable.id == ids["llm"])
            .values(capabilities=["vision", "retired_capability"])
        )
        await session.commit()
    async with pg_session_factory() as session:
        found = await describe_targets(session, [ids["llm"], "@chat"])
    assert found[ids["llm"]].capabilities == frozenset({ModelCapability.VISION})
    assert found["@chat"].capabilities == frozenset({ModelCapability.VISION})
