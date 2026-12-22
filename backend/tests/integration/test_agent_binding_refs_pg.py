"""智能体对工具绑定、HTTP 凭据的引用（PG，docs/design/toolhub-v1.md 7.3）。

- 只看未删除智能体的当前版本：旧版本、草稿、已删除的智能体里的引用都不算；
- 绑定取快照的 resources.bindings：被工具节点用到时 operations 是选的操作（按图里的顺序去重），
  只被智能体节点整体使用时为 None；凭据取 resources.http_credentials；
- 一类引用一条查询，查询为空时不查库；
- agent_names 只含没删除的智能体，一条查询，空列表不查库。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent.binding_refs import AgentToolhubReferences, register_agent_toolhub_references
from app.agent.dsl import Graph, Snapshot, SnapshotResources
from app.agent.enums import AgentStatus
from app.agent.tables import AgentTable, AgentVersionTable
from app.toolhub.service import ToolhubReference, ToolhubReferenceRegistry
from tests.helpers.agent_seed import make_snapshot, seed_agent, seed_version

pytestmark = pytest.mark.integration

OWNER = "u_owner"
START = {"id": "start", "type": "start"}
ANSWER = {"id": "answer", "type": "answer", "config": {"text": "好的"}}


def _graph(*nodes: dict[str, Any]) -> Graph:
    ordered = [START, *nodes, ANSWER]
    edges = [
        {"source": a["id"], "source_handle": "out", "target": b["id"]}
        for a, b in zip(ordered, ordered[1:], strict=False)
    ]
    return Graph.model_validate(
        {"dsl_version": 1, "kind": "chat", "nodes": ordered, "edges": edges}
    )


def _agent(*binding_ids: str) -> dict[str, Any]:
    config = {"query": "{{#start.query#}}", "tool_binding_ids": list(binding_ids)}
    return {"id": "agent", "type": "agent", "config": config}


def _tool(node_id: str, binding_id: str, operation: str) -> dict[str, Any]:
    config = {"binding_id": binding_id, "operation": operation}
    return {"id": node_id, "type": "tool", "config": config}


def _snapshot(
    graph: Graph, *, bindings: tuple[str, ...] = (), credentials: tuple[str, ...] = ()
) -> Snapshot:
    resources = SnapshotResources(bindings=list(bindings), http_credentials=list(credentials))
    return make_snapshot(graph, published_by=OWNER, resources=resources)


@dataclass(frozen=True, slots=True)
class Published:
    agent: AgentTable
    version: AgentVersionTable

    def ref(self, kind: str, target: str, operations: tuple[str, ...] | None) -> ToolhubReference:
        return ToolhubReference(
            kind="binding" if kind == "binding" else "http_credential",
            target_id=target,
            agent_id=str(self.agent.id),
            agent_name=self.agent.name,
            agent_version_id=str(self.version.id),
            version=self.version.version,
            operations=operations,
        )


@dataclass(frozen=True, slots=True)
class World:
    mixed: Published  # 智能体节点整体用 b_1，工具节点选了 b_1、b_2 的操作；凭据 hc_1
    whole: Published  # 只有智能体节点整体用 b_2
    creds: Published  # 只有凭据 hc_1、hc_2
    deleted: AgentTable  # 已删除，当前版本引用 b_1、hc_1


@contextmanager
def _counting(engine: AsyncEngine) -> Iterator[list[str]]:
    """记下这段时间里发到数据库的语句。"""
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


@pytest.fixture
async def world(pg_session_factory: async_sessionmaker[AsyncSession]) -> World:
    mixed_graph = _graph(
        _agent("b_1"),
        _tool("t1", "b_2", "send"),
        _tool("t2", "b_2", "draft"),
        _tool("t3", "b_2", "send"),
        _tool("t4", "b_1", "search"),
    )
    async with pg_session_factory() as session:
        mixed = await seed_agent(session, owner_id=OWNER, name="混用")
        # 旧版本的引用不算
        await seed_version(
            session, mixed, version=1, snapshot=_snapshot(_graph(), bindings=("b_old",))
        )
        mixed_v2 = await seed_version(
            session,
            mixed,
            version=2,
            snapshot=_snapshot(mixed_graph, bindings=("b_1", "b_2"), credentials=("hc_1",)),
        )
        whole = await seed_agent(session, owner_id=OWNER, name="整体")
        whole_v1 = await seed_version(
            session, whole, snapshot=_snapshot(_graph(_agent("b_2")), bindings=("b_2",))
        )
        creds = await seed_agent(session, owner_id=OWNER, name="只用凭据")
        creds_v1 = await seed_version(
            session, creds, snapshot=_snapshot(_graph(), credentials=("hc_2", "hc_1"))
        )
        deleted = await seed_agent(
            session, owner_id=OWNER, name="已删除", status=AgentStatus.DELETED
        )
        await seed_version(
            session,
            deleted,
            snapshot=_snapshot(_graph(_agent("b_1")), bindings=("b_1",), credentials=("hc_1",)),
        )
        # 没发布过：草稿里的引用不算
        await seed_agent(session, owner_id=OWNER, name="草稿", graph=_graph(_agent("b_1")))
        await session.commit()
    return World(
        mixed=Published(mixed, mixed_v2),
        whole=Published(whole, whole_v1),
        creds=Published(creds, creds_v1),
        deleted=deleted,
    )


def _by_agent(refs: list[ToolhubReference]) -> list[ToolhubReference]:
    """先绑定、后凭据，各按智能体 id、再按目标 ID 排。"""
    return sorted(
        refs, key=lambda ref: (ref.kind != "binding", uuid.UUID(ref.agent_id), ref.target_id)
    )


async def test_references_come_from_current_versions_of_live_agents(
    world: World, pg_session_factory: async_sessionmaker[AsyncSession], pg_engine: AsyncEngine
) -> None:
    source = AgentToolhubReferences()
    async with pg_session_factory() as session:
        with _counting(pg_engine) as statements:
            found = await source.find_references(
                session,
                binding_ids=["b_2", "b_1", "b_old", "", "b_1"],
                credential_ids=["hc_1", "hc_2", "hc_none"],
            )
    expected = [
        # 工具节点选了 b_1 的操作：智能体节点整体用不影响，给出工具节点的
        world.mixed.ref("binding", "b_1", ("search",)),
        world.mixed.ref("binding", "b_2", ("send", "draft")),
        world.whole.ref("binding", "b_2", None),
        world.mixed.ref("http_credential", "hc_1", None),
        world.creds.ref("http_credential", "hc_1", None),
        world.creds.ref("http_credential", "hc_2", None),
    ]
    assert found == _by_agent(expected)
    # 一类引用一条查询
    assert len(statements) == 2


async def test_empty_queries_do_not_touch_the_database(
    world: World, pg_session_factory: async_sessionmaker[AsyncSession], pg_engine: AsyncEngine
) -> None:
    source = AgentToolhubReferences()
    async with pg_session_factory() as session:
        with _counting(pg_engine) as statements:
            assert await source.find_references(session) == []
            assert await source.find_references(session, binding_ids=[""]) == []
            assert await source.agent_names(session, []) == {}
            assert await source.agent_names(session, ["不是 UUID"]) == {}
        only_bindings = await source.find_references(session, binding_ids=["b_2"])
    assert statements == []
    assert {ref.kind for ref in only_bindings} == {"binding"}


async def test_agent_names_only_list_live_agents(
    world: World, pg_session_factory: async_sessionmaker[AsyncSession], pg_engine: AsyncEngine
) -> None:
    source = AgentToolhubReferences()
    wanted = [
        str(world.mixed.agent.id),
        str(world.creds.agent.id),
        str(world.deleted.id),
        str(uuid.uuid4()),
        "不是 UUID",
    ]
    async with pg_session_factory() as session:
        with _counting(pg_engine) as statements:
            names = await source.agent_names(session, wanted)
    assert names == {str(world.mixed.agent.id): "混用", str(world.creds.agent.id): "只用凭据"}
    assert len(statements) == 1


async def test_registered_source_answers_through_the_registry(
    world: World, pg_session_factory: async_sessionmaker[AsyncSession]
) -> None:
    registry = ToolhubReferenceRegistry()
    register_agent_toolhub_references(registry)
    async with pg_session_factory() as session:
        found = await registry.find_all(session, binding_ids=["b_2"], credential_ids=["hc_2"])
        names = await registry.agent_names(session, [str(world.whole.agent.id)])
    assert found == _by_agent(
        [
            world.mixed.ref("binding", "b_2", ("send", "draft")),
            world.whole.ref("binding", "b_2", None),
            world.creds.ref("http_credential", "hc_2", None),
        ]
    )
    assert names == {str(world.whole.agent.id): "整体"}
