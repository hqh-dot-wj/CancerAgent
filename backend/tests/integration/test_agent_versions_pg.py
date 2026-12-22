"""发布、回滚、覆盖草稿、版本列表（PG，docs/design/agent-v1.md 第 12.3–12.5、19 节）。

库里装上迁移 0010 的触发器（集成夹具按 ORM 建表，不带触发器）：agent_version 一旦写入就不能改，
整个流程里任何一步改了版本行都会当场报错。

- 发布写一个新版本并切换当前版本；之后改草稿不影响线上版本；
- 回滚只切换当前版本，马上生效；按目标版本发布人的权限复查资源，不通过就拒绝、记失败审计；
- 覆盖草稿用历史版本的图，revision 加 1，当前版本不变；
- 发布时图有 error 级问题、没有模型的使用权（含检索参数里另选的重排模型），
  返回 400 GRAPH_INVALID，不写版本。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent import service
from app.agent.drafts import draft_etag
from app.agent.dsl import SnapshotLimits
from app.agent.tables import AgentTable, AgentVersionTable
from app.core.config import Settings
from app.core.pagination import CursorPayload, encode_cursor
from app.iam.permissions import EVERYONE, Level, ResourceType
from app.iam.ports import UserRecord
from app.model_hub.domain import ModelCategory
from tests.helpers.agent_app import (
    AGENTS_URL,
    CHAT_MODEL,
    RERANK_MODEL,
    AgentTestApp,
    agent_knowledge,
    audit_rows,
    build_agent_app,
    grant,
    graph_with_model,
    install_fake_targets,
    revoke,
    user_subject,
)
from tests.helpers.agent_seed import seed_agent
from tests.helpers.knowledge_app import create_user
from tests.helpers.knowledge_seed import seed_kb

pytestmark = pytest.mark.integration

# 和迁移 0010 的 _make_agent_version_immutable 一致
IMMUTABLE_DDL = (
    """
    CREATE FUNCTION agent_version_reject_update() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'agent_version 发布后不可修改，拒绝 %', TG_OP;
    END;
    $$
    """,
    "CREATE TRIGGER agent_version_immutable BEFORE UPDATE ON agent_version "
    "FOR EACH ROW EXECUTE FUNCTION agent_version_reject_update()",
)


@pytest.fixture
async def harness(
    pg_engine: AsyncEngine,
    pg_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AgentTestApp]:
    async with pg_engine.begin() as conn:
        await conn.execute(text("DROP FUNCTION IF EXISTS agent_version_reject_update() CASCADE"))
        for statement in IMMUTABLE_DDL:
            await conn.execute(text(statement))
    app = build_agent_app(pg_session_factory, settings=test_settings)
    app.targets = install_fake_targets(monkeypatch)
    app.targets.add(CHAT_MODEL)
    try:
        yield app
    finally:
        await app.aclose()


async def _seed(harness: AgentTestApp, owner: UserRecord, **kwargs: Any) -> str:
    async with harness.factory() as session:
        row = await seed_agent(session, owner_id=owner.id, **kwargs)
        await session.commit()
    return str(row.id)


async def _publish(client: Any, agent_id: str, revision: int, note: str = "") -> Any:
    return await client.post(
        f"{AGENTS_URL}/{agent_id}/publish",
        json={"note": note},
        headers={"If-Match": draft_etag(revision)},
    )


async def _live(harness: AgentTestApp, agent_id: str) -> service.CompiledSnapshot:
    async with harness.factory() as session:
        return await service.load_published_snapshot(session, agent_id)


async def _version_count(harness: AgentTestApp) -> int:
    async with harness.factory() as session:
        stmt = select(func.count()).select_from(AgentVersionTable)
        return int((await session.execute(stmt)).scalar_one())


async def test_publish_edit_rollback_and_restore(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    await grant(harness.factory, ResourceType.MODEL, CHAT_MODEL, EVERYONE, Level.USE)
    agent_id = await _seed(harness, owner, graph=graph_with_model(system_prompt="第一版"))
    client = await harness.login(owner)
    url = f"{AGENTS_URL}/{agent_id}"

    first = await _publish(client, agent_id, 1, note="上线")
    assert first.status_code == HTTPStatus.CREATED, first.text
    v1 = first.json()
    assert (v1["version"], v1["note"], v1["is_current"]) == (1, "上线", True)
    assert v1["published_by"]["id"] == owner.id
    live = await _live(harness, agent_id)
    assert (live.agent_version_id, live.version) == (v1["id"], 1)
    assert live.snapshot.limits == SnapshotLimits(
        max_node_executions=harness.settings.runtime_chat_max_node_executions,
        timeout_seconds=harness.settings.runtime_chat_timeout_seconds,
        max_run_tokens=harness.settings.runtime_chat_max_run_tokens,
    )
    assert live.snapshot.resources.models == [CHAT_MODEL]
    assert (await client.get(url)).json()["has_unpublished_changes"] is False

    # 改草稿不影响线上版本
    edited = graph_with_model(system_prompt="第二版")
    saved = await client.put(
        f"{url}/draft",
        json={"graph": edited.model_dump(mode="json")},
        headers={"If-Match": draft_etag(1)},
    )
    assert saved.json()["has_unpublished_changes"] is True
    assert (await _live(harness, agent_id)).snapshot.graph == graph_with_model(
        system_prompt="第一版"
    )

    second = await _publish(client, agent_id, 2)
    assert second.json()["version"] == 2
    assert (await _live(harness, agent_id)).snapshot.graph == edited

    rolled = await client.post(f"{url}/rollback", json={"version_id": v1["id"]})
    assert rolled.status_code == HTTPStatus.OK, rolled.text
    assert rolled.json()["current_version"]["version"] == 1
    assert (await _live(harness, agent_id)).version == 1  # 马上生效

    versions = (await client.get(f"{url}/versions")).json()
    assert [(item["version"], item["is_current"]) for item in versions["items"]] == [
        (2, False),
        (1, True),
    ]
    paged = (await client.get(f"{url}/versions", params={"limit": 1})).json()
    assert [item["version"] for item in paged["items"]] == [2]
    rest = await client.get(f"{url}/versions", params={"cursor": paged["next_cursor"]})
    assert [item["version"] for item in rest.json()["items"]] == [1]
    forged = encode_cursor(CursorPayload(sort_value="二", id=v1["id"]))
    bad = await client.get(f"{url}/versions", params={"cursor": forged})
    assert bad.json()["code"] == "INVALID_CURSOR"
    detail = (await client.get(f"{url}/versions/{second.json()['id']}")).json()
    assert detail["graph"] == edited.model_dump(mode="json")
    assert detail["shape"] == "simple"

    restored = await client.post(
        f"{url}/versions/{v1['id']}/restore-draft", headers={"If-Match": draft_etag(2)}
    )
    assert restored.status_code == HTTPStatus.OK, restored.text
    assert restored.json()["revision"] == 3
    assert restored.headers["ETag"] == draft_etag(3)
    assert restored.json()["graph"] == graph_with_model(system_prompt="第一版").model_dump(
        mode="json"
    )
    assert (await _live(harness, agent_id)).version == 1

    rows = await audit_rows(harness.factory, agent_id)
    assert [row.action for row in rows] == [
        "agent.publish",
        "agent.publish",
        "agent.rollback",
        "agent.draft.restore",
    ]
    assert rows[2].summary == {"from_version": 2, "to_version": 1}


async def test_versions_cannot_be_updated(harness: AgentTestApp) -> None:
    """触发器确实装上了：上面的流程没有改过版本行，直接改会被拒绝。"""
    owner = await create_user(harness.factory, "owner")
    await grant(harness.factory, ResourceType.MODEL, CHAT_MODEL, EVERYONE, Level.USE)
    agent_id = await _seed(harness, owner, graph=graph_with_model())
    client = await harness.login(owner)
    assert (await _publish(client, agent_id, 1)).status_code == HTTPStatus.CREATED
    async with harness.factory() as session:
        with pytest.raises(DBAPIError, match="发布后不可修改"):
            await session.execute(update(AgentVersionTable).values(note="改"))


async def test_publish_rejects_problems_and_audits(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    no_model = await _seed(harness, owner)
    client = await harness.login(owner)
    rejected = await _publish(client, no_model, 1)
    assert rejected.status_code == HTTPStatus.BAD_REQUEST
    assert rejected.json()["code"] == "GRAPH_INVALID"
    assert [item["code"] for item in rejected.json()["issues"]] == ["FIELD_REQUIRED"]
    rows = await audit_rows(harness.factory, no_model)
    assert [(row.action, row.outcome, row.error_code) for row in rows] == [
        ("agent.publish", "failure", "GRAPH_INVALID")
    ]
    assert rows[0].summary["codes"] == ["FIELD_REQUIRED"]

    # 没有模型的使用权
    agent_id = await _seed(harness, owner, graph=graph_with_model())
    denied = await _publish(client, agent_id, 1)
    assert [item["code"] for item in denied.json()["issues"]] == ["MODEL_NOT_USABLE"]
    assert await _version_count(harness) == 0
    await grant(harness.factory, ResourceType.MODEL, CHAT_MODEL, user_subject(owner), Level.USE)
    assert (await _publish(client, agent_id, 1)).status_code == HTTPStatus.CREATED

    missing = await client.post(f"{AGENTS_URL}/{agent_id}/publish", json={})
    assert missing.status_code == HTTPStatus.PRECONDITION_REQUIRED
    stale = await _publish(client, agent_id, 7)
    assert stale.json()["code"] == "ETAG_MISMATCH"


async def test_rollback_rechecks_with_the_publisher(harness: AgentTestApp) -> None:
    factory = harness.factory
    owner = await create_user(factory, "owner")
    editor = await create_user(factory, "editor")
    agent_id = await _seed(harness, owner, graph=graph_with_model())
    await grant(factory, ResourceType.AGENT, agent_id, user_subject(editor), Level.EDIT)
    await grant(factory, ResourceType.MODEL, CHAT_MODEL, user_subject(owner), Level.USE)
    owner_client = await harness.login(owner)
    v1 = (await _publish(owner_client, agent_id, 1)).json()
    await grant(factory, ResourceType.MODEL, CHAT_MODEL, user_subject(editor), Level.USE)
    editor_client = await harness.login(editor)
    assert (await _publish(editor_client, agent_id, 1)).json()["version"] == 2

    # v1 的发布人失去了模型的使用权：编辑人自己有也不行，回滚按 v1 发布人的权限查
    await revoke(factory, ResourceType.MODEL, CHAT_MODEL)
    await grant(factory, ResourceType.MODEL, CHAT_MODEL, user_subject(editor), Level.USE)
    rolled = await editor_client.post(
        f"{AGENTS_URL}/{agent_id}/rollback", json={"version_id": v1["id"]}
    )
    assert rolled.status_code == HTTPStatus.BAD_REQUEST
    issues = rolled.json()["issues"]
    assert [(item["code"], item["node_id"]) for item in issues] == [("MODEL_NOT_USABLE", "agent")]
    assert (await _live(harness, agent_id)).version == 2
    rows = await audit_rows(factory, agent_id)
    assert (rows[-1].action, rows[-1].outcome) == ("agent.rollback", "failure")


async def test_rollback_and_version_lookups_stay_inside_the_agent(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    await grant(harness.factory, ResourceType.MODEL, CHAT_MODEL, EVERYONE, Level.USE)
    client = await harness.login(owner)
    never = await _seed(harness, owner)
    response = await client.post(
        f"{AGENTS_URL}/{never}/rollback", json={"version_id": "not-a-uuid"}
    )
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "AGENT_NOT_PUBLISHED"

    first = await _seed(harness, owner, graph=graph_with_model())
    other = await _seed(harness, owner, graph=graph_with_model())
    v1 = (await _publish(client, first, 1)).json()
    foreign = (await _publish(client, other, 1)).json()
    for version_id in (foreign["id"], "not-a-uuid"):
        rolled = await client.post(
            f"{AGENTS_URL}/{first}/rollback", json={"version_id": version_id}
        )
        assert rolled.json()["code"] == "AGENT_VERSION_NOT_FOUND"
        detail = await client.get(f"{AGENTS_URL}/{first}/versions/{version_id}")
        assert detail.status_code == HTTPStatus.NOT_FOUND
        assert detail.json()["code"] == "AGENT_VERSION_NOT_FOUND"
    # 回滚到当前版本什么都不做
    same = await client.post(f"{AGENTS_URL}/{first}/rollback", json={"version_id": v1["id"]})
    assert same.status_code == HTTPStatus.OK
    assert [row.action for row in await audit_rows(harness.factory, first)] == ["agent.publish"]
    async with harness.factory() as session:
        row = await session.get(AgentTable, uuid.UUID(first))
        assert row is not None and str(row.current_version_id) == v1["id"]


async def test_unusable_rerank_model_blocks_publish(harness: AgentTestApp) -> None:
    """检索参数里另选的重排模型运行时原样传给知识库检索：没有使用权就不能发布。"""
    owner = await create_user(harness.factory, "owner")
    await grant(harness.factory, ResourceType.MODEL, CHAT_MODEL, EVERYONE, Level.USE)
    harness.targets.add(RERANK_MODEL, category=ModelCategory.RERANK)
    async with harness.factory() as session:
        kb_id = str((await seed_kb(session, owner_id=owner.id)).id)
        await session.commit()
    knowledge = agent_knowledge([kb_id], rerank_model_or_route=RERANK_MODEL)
    agent_id = await _seed(harness, owner, graph=graph_with_model(knowledge=knowledge))
    client = await harness.login(owner)

    denied = await _publish(client, agent_id, 1)
    assert denied.status_code == HTTPStatus.BAD_REQUEST, denied.text
    issues = denied.json()["issues"]
    assert [(item["code"], item["node_id"], item["path"]) for item in issues] == [
        ("MODEL_NOT_USABLE", "agent", "/config/knowledge/options/rerank_model_or_route")
    ]
    assert await _version_count(harness) == 0

    await grant(harness.factory, ResourceType.MODEL, RERANK_MODEL, user_subject(owner), Level.USE)
    assert (await _publish(client, agent_id, 1)).status_code == HTTPStatus.CREATED
    resources = (await _live(harness, agent_id)).snapshot.resources
    assert (resources.models, resources.knowledge_bases) == ([CHAT_MODEL, RERANK_MODEL], [kb_id])
