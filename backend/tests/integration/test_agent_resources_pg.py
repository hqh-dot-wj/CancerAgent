"""智能体的 IAM 资源解析器和模型引用源（PG，docs/design/agent-v1.md 第 11.1、11.2 节）。

- 解析器：已删除的按不存在处理；转移单个、统计名下、转移名下全部（已删除的也转）；
- 模型引用：未删除智能体的草稿和当前版本里的模型、备用模型、路由别名，以及检索参数里
  另选的重排、查询改写模型；历史版本不算。
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dsl import Graph, default_graph
from app.agent.enums import AgentKind, AgentStatus
from app.agent.model_refs import AGENT_DESCRIBE_KIND, AgentModelReferences
from app.agent.resources import AgentResolver
from app.iam.permissions import ResourceType
from app.iam.resources import ResourceRef
from app.model_hub.service import ReferenceKind, ReferenceQuery
from tests.helpers.agent_app import CHAT_MODEL, RERANK_MODEL, agent_knowledge, graph_with_model
from tests.helpers.agent_seed import make_snapshot, seed_agent, seed_version

pytestmark = pytest.mark.integration


async def test_resolver(pg_session: AsyncSession) -> None:
    first = await seed_agent(pg_session, owner_id="u1", name="甲")
    second = await seed_agent(pg_session, owner_id="u1", name="乙")
    gone = await seed_agent(pg_session, owner_id="u1", status=AgentStatus.DELETED)
    resolver = AgentResolver(pg_session)
    assert await resolver.get_resource(str(first.id)) == ResourceRef(
        ResourceType.AGENT, str(first.id), owner_id="u1", name="甲"
    )
    for missing in (str(gone.id), "not-a-uuid"):
        assert await resolver.get_resource(missing) is None
    await resolver.transfer_owner(str(first.id), "u2")
    assert await resolver.count_owned("u1") == 1
    moved = await resolver.transfer_all_owned("u1", "u3")
    assert set(moved) == {str(second.id), str(gone.id)}
    assert await resolver.count_owned("u3") == 1
    ref = await resolver.get_resource(str(first.id))
    assert ref is not None and ref.owner_id == "u2"


async def test_model_references(pg_session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with pg_session_factory() as session:
        drafting = await seed_agent(
            session,
            owner_id="u1",
            name="在改",
            graph=graph_with_model(model=CHAT_MODEL, fallback_models=["@chat"]),
        )
        await seed_version(
            session,
            drafting,
            snapshot=make_snapshot(graph_with_model(model="mdl_live"), published_by="u1"),
        )
        await seed_agent(
            session,
            owner_id="u1",
            name="已删除",
            graph=graph_with_model(),
            status=AgentStatus.DELETED,
        )
        history = await seed_agent(session, owner_id="u1", name="历史")
        old = make_snapshot(graph_with_model(model="mdl_history"), published_by="u1")
        await seed_version(session, history, snapshot=old)
        blank = make_snapshot(default_graph(AgentKind.CHAT), published_by="u1")
        await seed_version(session, history, version=2, snapshot=blank)
        await session.commit()

    query = ReferenceQuery(
        model_ids=(CHAT_MODEL, "mdl_live", "mdl_history", "mdl_unused"), route_aliases=("@chat",)
    )
    source = AgentModelReferences()
    async with pg_session_factory() as session:
        found = await source.find_references(session, query)
        names = await source.describe(session, AGENT_DESCRIBE_KIND, [str(drafting.id), "bad"])
        assert await source.describe(session, "kb", [str(drafting.id)]) == {}
        assert await source.find_references(session, ReferenceQuery(space_ids=(1,))) == []
    assert sorted((ref.id, ref.field, ref.target, ref.label) for ref in found) == sorted(
        [
            (str(drafting.id), "draft", CHAT_MODEL, "在改"),
            (str(drafting.id), "draft", "@chat", "在改"),
            (str(drafting.id), "current_version", "mdl_live", "在改"),
        ]
    )
    assert {ref.kind for ref in found} == {ReferenceKind.AGENT}
    assert names == {str(drafting.id): "在改"}


async def _references(
    factory: async_sessionmaker[AsyncSession], graph: Graph, query: ReferenceQuery
) -> list[tuple[str, str]]:
    async with factory() as session:
        await seed_agent(session, owner_id="u1", name="检索", graph=graph)
        await session.commit()
    async with factory() as session:
        found = await AgentModelReferences().find_references(session, query)
    return sorted((ref.field, ref.target) for ref in found)


async def test_retrieval_option_models_are_references(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    knowledge = agent_knowledge(
        ["kb"], rerank_model_or_route=RERANK_MODEL, query_model_or_route="@rewrite"
    )
    query = ReferenceQuery(model_ids=(CHAT_MODEL, RERANK_MODEL), route_aliases=("@rewrite",))
    found = await _references(pg_session_factory, graph_with_model(knowledge=knowledge), query)
    assert found == sorted([("draft", CHAT_MODEL), ("draft", RERANK_MODEL), ("draft", "@rewrite")])


async def test_reference_only_in_retrieval_options(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    data = default_graph(AgentKind.CHAT).model_dump(mode="json")
    options = {"rerank_model_or_route": RERANK_MODEL}
    retrieval = {"kb_ids": ["kb"], "options": options}
    data["nodes"].append({"id": "kr", "type": "knowledge_retrieval", "config": retrieval})
    query = ReferenceQuery(model_ids=(RERANK_MODEL,))
    found = await _references(pg_session_factory, Graph.model_validate(data), query)
    assert found == [("draft", RERANK_MODEL)]
