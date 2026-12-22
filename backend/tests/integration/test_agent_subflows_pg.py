"""子流程、智能体工具（PG，docs/design/agent-v1.md 第 13.3、13.4、28.4 节）。

- 按版本 id 批量取输入输出：已删除的智能体的版本不算；当前版本的输入输出；
- GET /agents/{id}/io-schema：要 use；没有当前版本 409 AGENT_NOT_PUBLISHED；
- 发布：快照的 subflows 锁定目标当时的当前版本，resources.agents 记目标；发布人看不到目标
  报 SUBFLOW_NOT_FOUND，只能看报 SUBFLOW_NOT_USABLE；调用链跨版本查深度和环；
- 回滚按锁定的版本核对：目标后来改了输出，按当前版本发布不过，回滚照样可以；
- 运行时复查：锁定的版本找不到、发布人失去 use、目标被删，都是 REPUBLISH_REQUIRED。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Mapping
from http import HTTPStatus
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import service
from app.agent.drafts import draft_etag
from app.agent.dsl import Graph, Snapshot, SnapshotResources, VarType, default_graph
from app.agent.enums import AgentKind, AgentStatus
from app.agent.tables import AgentTable
from app.core.config import Settings
from app.iam.permissions import Level, ResourceType
from app.iam.ports import UserRecord
from app.runtime.access import make_access_check
from app.runtime.enums import RunErrorCode
from tests.helpers.agent_app import (
    AGENTS_URL,
    CHAT_MODEL,
    AgentTestApp,
    build_agent_app,
    grant,
    install_fake_targets,
    revoke,
    user_subject,
)
from tests.helpers.agent_seed import make_snapshot, seed_agent, seed_version
from tests.helpers.knowledge_app import create_user

pytestmark = pytest.mark.integration

AGENT = ResourceType.AGENT
TARGET_INPUTS = [
    {"name": "topic", "type": "string", "required": True},
    {"name": "count", "type": "number"},
]
TARGET_OUTPUTS = [
    {"name": "summary", "value": {"ref": ["start", "topic"]}},
    {"name": "total", "value": {"ref": ["start", "count"]}},
]
OUTPUT_FIELDS = [{"name": "summary", "type": "string"}, {"name": "total", "type": "number"}]


@pytest.fixture
async def harness(
    pg_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AgentTestApp]:
    app = build_agent_app(pg_session_factory, settings=test_settings)
    app.targets = install_fake_targets(monkeypatch)
    app.targets.add(CHAT_MODEL)
    try:
        yield app
    finally:
        await app.aclose()


def _task(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> Graph:
    return Graph.model_validate({"dsl_version": 1, "kind": "task", "nodes": nodes, "edges": edges})


def target_graph(outputs: list[dict[str, Any]] = TARGET_OUTPUTS) -> Graph:
    nodes = [
        {"id": "start", "type": "start", "config": {"inputs": TARGET_INPUTS}},
        {"id": "end", "type": "end", "config": {"outputs": outputs}},
    ]
    return _task(nodes, [{"source": "start", "source_handle": "out", "target": "end"}])


def caller_graph(agent_id: str) -> Graph:
    """start（topic）→ 子流程 sub → end（result 取 sub.summary）。"""
    config = {
        "agent_id": agent_id,
        "inputs": {"topic": {"ref": ["start", "topic"]}},
        "output_fields": OUTPUT_FIELDS,
    }
    nodes = [
        {"id": "start", "type": "start", "config": {"inputs": TARGET_INPUTS[:1]}},
        {"id": "sub", "type": "subflow", "config": config},
        {
            "id": "end",
            "type": "end",
            "config": {"outputs": [{"name": "result", "value": {"ref": ["sub", "summary"]}}]},
        },
    ]
    edges = [
        {"source": "start", "source_handle": "out", "target": "sub"},
        {"source": "sub", "source_handle": "out", "target": "end"},
    ]
    return _task(nodes, edges)


def _locked(
    graph: Graph, publisher: str, subflows: Mapping[str, str], agents: list[str]
) -> Snapshot:
    resources = SnapshotResources(agents=agents)
    snapshot = make_snapshot(graph, published_by=publisher, resources=resources)
    return snapshot.model_copy(update={"subflows": dict(subflows)})


async def _target(
    harness: AgentTestApp,
    owner: UserRecord,
    *,
    subflows: Mapping[str, str] | None = None,
    status: AgentStatus = AgentStatus.ACTIVE,
) -> tuple[str, str]:
    """已发布的任务型目标；subflows 是它的快照里锁定的版本。返回（智能体 id，版本 id）。"""
    graph = target_graph()
    async with harness.factory() as session:
        row = await seed_agent(
            session,
            owner_id=owner.id,
            kind=AgentKind.TASK,
            name="写摘要",
            graph=graph,
            status=status,
        )
        snapshot = _locked(graph, owner.id, subflows or {}, [])
        version = await seed_version(session, row, snapshot=snapshot)
        await session.commit()
    return str(row.id), str(version.id)


async def _caller(harness: AgentTestApp, owner: UserRecord, target: str) -> str:
    async with harness.factory() as session:
        row = await seed_agent(
            session, owner_id=owner.id, kind=AgentKind.TASK, graph=caller_graph(target)
        )
        await session.commit()
    return str(row.id)


async def _publish(client: Any, agent_id: str) -> Any:
    return await client.post(
        f"{AGENTS_URL}/{agent_id}/publish", json={"note": ""}, headers={"If-Match": draft_etag(1)}
    )


def _codes(response: Any) -> list[str]:
    assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
    assert response.json()["code"] == "GRAPH_INVALID"
    return [item["code"] for item in response.json()["issues"]]


async def _mark_deleted(harness: AgentTestApp, agent_id: str) -> None:
    async with harness.factory() as session:
        await session.execute(
            update(AgentTable)
            .where(AgentTable.id == uuid.UUID(agent_id))
            .values(status=AgentStatus.DELETED.value)
        )
        await session.commit()


async def test_describe_versions_and_current_io(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    target, version = await _target(harness, owner)
    gone, gone_version = await _target(harness, owner, status=AgentStatus.DELETED)
    async with harness.factory() as session:
        unpublished = await seed_agent(session, owner_id=owner.id)
        await session.commit()
    async with harness.factory() as session:
        wanted = [version.upper(), gone_version, str(uuid.uuid4()), "not-a-uuid"]
        found = await service.describe_versions(session, wanted)
        current = await service.describe_current_io(session, target)
        others = [str(unpublished.id), gone, "not-a-uuid"]
        missing = [await service.describe_current_io(session, key) for key in others]
    # 键是传进来的原文；已删除的智能体的版本不在结果里
    assert list(found) == [version.upper()]
    io = found[version.upper()]
    assert (io.agent_id, io.version_id, io.name, io.kind) == (
        target,
        version,
        "写摘要",
        AgentKind.TASK,
    )
    assert [(item.name, item.required) for item in io.inputs] == [("topic", True), ("count", False)]
    outputs = [(item.name, item.type) for item in io.outputs]
    assert outputs == [("summary", VarType.STRING), ("total", VarType.NUMBER)]
    assert current == io
    assert missing == [None, None, None]


async def test_io_schema_needs_use_and_a_current_version(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    viewer = await create_user(harness.factory, "viewer")
    user = await create_user(harness.factory, "user")
    target, version = await _target(harness, owner)
    gone, _ = await _target(harness, owner, status=AgentStatus.DELETED)
    async with harness.factory() as session:
        chat = await seed_agent(session, owner_id=owner.id, kind=AgentKind.CHAT, name="客服")
        chat_version = await seed_version(session, chat)
        unpublished = await seed_agent(session, owner_id=owner.id)
        await session.commit()
    await grant(harness.factory, AGENT, target, user_subject(viewer), Level.VIEW)
    await grant(harness.factory, AGENT, target, user_subject(user), Level.USE)

    def url(agent_id: object) -> str:
        return f"{AGENTS_URL}/{agent_id}/io-schema"

    response = await (await harness.login(user)).get(url(target))
    assert response.status_code == HTTPStatus.OK, response.text
    body = response.json()
    assert (body["agent_id"], body["version_id"], body["kind"]) == (target, version, "task")
    assert [(item["name"], item["required"]) for item in body["inputs"]] == [
        ("topic", True),
        ("count", False),
    ]
    assert body["outputs"] == [
        {"name": "summary", "type": "string"},
        {"name": "total", "type": "number"},
    ]
    denied = await (await harness.login(viewer)).get(url(target))
    assert (denied.status_code, denied.json()["code"]) == (
        HTTPStatus.FORBIDDEN,
        "PERMISSION_DENIED",
    )
    client = await harness.login(owner)
    chat_io = (await client.get(url(chat.id))).json()
    assert chat_io["version_id"] == str(chat_version.id)
    assert [(item["name"], item["type"]) for item in chat_io["inputs"]] == [("query", "string")]
    assert chat_io["outputs"] == [{"name": "text", "type": "string"}]
    draft_only = await client.get(url(unpublished.id))
    assert (draft_only.status_code, draft_only.json()["code"]) == (
        HTTPStatus.CONFLICT,
        "AGENT_NOT_PUBLISHED",
    )
    deleted = await client.get(url(gone))
    assert deleted.status_code == HTTPStatus.NOT_FOUND


async def test_publish_locks_the_target_versions(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    editor = await create_user(harness.factory, "editor")
    target, version = await _target(harness, owner)
    caller = await _caller(harness, owner, target)
    await grant(harness.factory, AGENT, caller, user_subject(editor), Level.EDIT)
    client = await harness.login(editor)
    # 编辑者对目标没有授权：看不到按不存在报；只能看报没有使用权
    assert _codes(await _publish(client, caller)) == ["SUBFLOW_NOT_FOUND"]
    await grant(harness.factory, AGENT, target, user_subject(editor), Level.VIEW)
    assert _codes(await _publish(client, caller)) == ["SUBFLOW_NOT_USABLE"]
    await grant(harness.factory, AGENT, target, user_subject(editor), Level.USE)
    published = await _publish(client, caller)
    assert published.status_code == HTTPStatus.CREATED, published.text
    async with harness.factory() as session:
        live = await service.load_published_snapshot(session, caller)
    assert live.snapshot.subflows == {"sub": version}
    assert live.snapshot.resources.agents == [target]


async def test_call_chain_is_checked_across_versions(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    # 自己 → B → C → D：D 在第三层
    _, deepest = await _target(harness, owner)
    _, third = await _target(harness, owner, subflows={"sub": deepest})
    second, _ = await _target(harness, owner, subflows={"sub": third})
    client = await harness.login(owner)
    too_deep = await _caller(harness, owner, second)
    assert _codes(await _publish(client, too_deep)) == ["CALL_DEPTH_EXCEEDED"]
    # 自己 → E → 自己的旧版本：环
    async with harness.factory() as session:
        row = await seed_agent(session, owner_id=owner.id, kind=AgentKind.TASK)
        old = await seed_version(session, row)
        await session.commit()
    back, _ = await _target(harness, owner, subflows={"sub": str(old.id)})
    async with harness.factory() as session:
        await session.execute(
            update(AgentTable)
            .where(AgentTable.id == row.id)
            .values(draft=caller_graph(back).model_dump(mode="json"))
        )
        await session.commit()
    assert _codes(await _publish(client, str(row.id))) == ["CALL_CYCLE"]


async def test_rollback_checks_the_locked_versions(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    target, old = await _target(harness, owner)
    caller = await _caller(harness, owner, target)
    async with harness.factory() as session:
        row = await session.get(AgentTable, uuid.UUID(caller))
        target_row = await session.get(AgentTable, uuid.UUID(target))
        assert row is not None and target_row is not None
        locked = _locked(caller_graph(target), owner.id, {"sub": old}, [target])
        first = await seed_version(session, row, snapshot=locked)
        await seed_version(
            session, row, version=2, snapshot=_locked(target_graph(), owner.id, {}, [])
        )
        # 目标后来少了一个输出
        changed = _locked(target_graph(TARGET_OUTPUTS[:1]), owner.id, {}, [])
        await seed_version(session, target_row, version=2, snapshot=changed)
        await session.commit()
    client = await harness.login(owner)
    assert _codes(await _publish(client, caller)) == ["SUBFLOW_OUTPUTS_CHANGED"]
    rolled = await client.post(
        f"{AGENTS_URL}/{caller}/rollback", json={"version_id": str(first.id)}
    )
    assert rolled.status_code == HTTPStatus.OK, rolled.text


async def test_runtime_recheck_follows_the_targets(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    publisher = await create_user(harness.factory, "publisher")
    target, version = await _target(harness, owner)
    await grant(harness.factory, AGENT, target, user_subject(publisher), Level.USE)
    snapshot = _locked(caller_graph(target), publisher.id, {"sub": version}, [target])
    check = make_access_check(harness.app.state.iam_resources)

    async def recheck(item: Snapshot = snapshot) -> Any:
        async with harness.factory() as session:
            return await check(session, item)

    assert await recheck() is None
    # 简单对话没有调用点：不查智能体表
    assert (
        await recheck(make_snapshot(default_graph(AgentKind.CHAT), published_by=publisher.id))
        is None
    )
    lost_version = await recheck(
        snapshot.model_copy(update={"subflows": {"sub": str(uuid.uuid4())}})
    )
    assert lost_version is not None
    assert lost_version.code == RunErrorCode.REPUBLISH_REQUIRED
    await revoke(harness.factory, AGENT, target)
    lost_use = await recheck()
    assert lost_use is not None
    assert lost_use.code == RunErrorCode.REPUBLISH_REQUIRED
    assert target in lost_use.message
    await grant(harness.factory, AGENT, target, user_subject(publisher), Level.USE)
    assert await recheck() is None
    await _mark_deleted(harness, target)
    deleted = await recheck()
    assert deleted is not None
    assert deleted.code == RunErrorCode.REPUBLISH_REQUIRED
