"""智能体的增删改查（PG，docs/design/agent-v1.md 第 12.1、12.6、12.7、19 节）。

- 新建：新建人是所有者，草稿是这种类型的默认草稿；带 Idempotency-Key 时只建一次；
- 列表：可见范围拼进查询（所有者、授权、read_any / manage_any），action=use 只列能用的，
  published 按有没有当前版本过滤，每一项带 my_actions；
- 修改只改给了的字段；软删除之后一律 404，授权行一起删掉；写操作都记审计。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.drafts import draft_etag
from app.agent.dsl import default_graph
from app.agent.enums import AgentKind, AgentStatus
from app.agent.tables import AgentTable
from app.core.config import Settings
from app.core.pagination import CursorPayload, encode_cursor
from app.iam.permissions import Level, ResourceType
from app.iam.ports import UserRecord
from app.iam.repo import SqlAlchemyIamStore
from tests.helpers.agent_app import (
    AGENTS_URL,
    AgentTestApp,
    audit_rows,
    build_agent_app,
    grant,
    install_fake_targets,
    user_subject,
)
from tests.helpers.agent_seed import seed_agent, seed_version
from tests.helpers.knowledge_app import create_user

pytestmark = pytest.mark.integration

ALL_ACTIONS = ["api_key", "delete", "edit", "grant", "logs", "publish", "transfer", "use", "view"]


@pytest.fixture
async def harness(
    pg_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AgentTestApp]:
    app = build_agent_app(pg_session_factory, settings=test_settings)
    app.targets = install_fake_targets(monkeypatch)
    try:
        yield app
    finally:
        await app.aclose()


async def _seed(
    factory: async_sessionmaker[AsyncSession], owner: UserRecord, **kwargs: Any
) -> AgentTable:
    async with factory() as session:
        row = await seed_agent(session, owner_id=owner.id, **kwargs)
        await session.commit()
    return row


async def _count(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        stmt = select(func.count()).select_from(AgentTable)
        return int((await session.execute(stmt)).scalar_one())


async def test_create_returns_owner_and_default_draft(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner", permissions={"agent.create"})
    client = await harness.login(owner)
    body = {"name": "  售后客服 ", "kind": "chat", "description": "回答售后问题"}
    created = await client.post(AGENTS_URL, json=body)
    assert created.status_code == HTTPStatus.CREATED, created.text
    out = created.json()
    assert (out["name"], out["kind"], out["owner_id"]) == ("售后客服", "chat", owner.id)
    assert out["current_version"] is None
    assert out["has_unpublished_changes"] is True
    assert out["draft_revision"] == 1
    assert out["draft_updated_by"]["id"] == owner.id
    assert out["my_actions"] == ALL_ACTIONS

    draft = await client.get(f"{AGENTS_URL}/{out['id']}/draft")
    assert draft.status_code == HTTPStatus.OK
    assert draft.headers["ETag"] == draft_etag(1)
    assert draft.json()["graph"] == default_graph(AgentKind.CHAT).model_dump(mode="json")
    assert draft.json()["shape"] == "simple"
    assert [item["code"] for item in draft.json()["issues"]] == ["FIELD_REQUIRED"]

    rows = await audit_rows(harness.factory, out["id"])
    assert [(row.action, row.outcome) for row in rows] == [("agent.create", "success")]
    assert rows[0].summary == {"name": "售后客服", "kind": "chat"}


async def test_create_with_idempotency_key_runs_once(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner", permissions={"agent.create"})
    client = await harness.login(owner)
    body = {"name": "周报助手", "kind": "task"}
    headers = {"Idempotency-Key": "create-1"}
    first = await client.post(AGENTS_URL, json=body, headers=headers)
    again = await client.post(AGENTS_URL, json=body, headers=headers)
    assert first.status_code == again.status_code == HTTPStatus.CREATED
    assert again.json() == first.json()
    assert await _count(harness.factory) == 1
    changed = await client.post(AGENTS_URL, json={**body, "name": "别的"}, headers=headers)
    assert changed.status_code == HTTPStatus.CONFLICT
    assert changed.json()["code"] == "IDEMPOTENCY_KEY_CONFLICT"
    # 不带键时照常新建
    await client.post(AGENTS_URL, json=body)
    assert await _count(harness.factory) == 2


async def _ids(client: Any, **params: Any) -> list[str]:
    response = await client.get(AGENTS_URL, params=params)
    assert response.status_code == HTTPStatus.OK, response.text
    return [item["id"] for item in response.json()["items"]]


async def test_list_shows_only_what_the_user_may_see(harness: AgentTestApp) -> None:
    factory = harness.factory
    owner = await create_user(factory, "owner")
    chat = await _seed(factory, owner, name="售后客服")
    task = await _seed(factory, owner, kind=AgentKind.TASK, name="周报_助手")
    gone = await _seed(factory, owner, name="已删除", status=AgentStatus.DELETED)
    viewer = await create_user(factory, "viewer")
    await grant(factory, ResourceType.AGENT, str(task.id), user_subject(viewer), Level.VIEW)
    user = await create_user(factory, "user")
    await grant(factory, ResourceType.AGENT, str(chat.id), user_subject(user), Level.USE)
    reader = await create_user(factory, "reader", permissions={"agent.read_any"})
    manager = await create_user(factory, "manager", permissions={"agent.manage_any"})
    stranger = await create_user(factory, "stranger")

    newest_first = [str(task.id), str(chat.id)]
    assert await _ids(await harness.login(owner)) == newest_first
    assert await _ids(await harness.login(stranger)) == []
    assert await _ids(await harness.login(viewer)) == [str(task.id)]
    assert await _ids(await harness.login(viewer), action="use") == []
    assert await _ids(await harness.login(user), action="use") == [str(chat.id)]
    assert await _ids(await harness.login(reader)) == newest_first
    assert str(gone.id) not in await _ids(await harness.login(reader))

    listed = (await (await harness.login(manager)).get(AGENTS_URL)).json()
    assert [item["my_actions"] for item in listed["items"]] == [["delete", "grant", "transfer"]] * 2
    assert listed["total"] == 2


async def test_list_filters_and_pages(harness: AgentTestApp) -> None:
    factory = harness.factory
    owner = await create_user(factory, "owner")
    chat = await _seed(factory, owner, name="售后客服")
    task = await _seed(factory, owner, kind=AgentKind.TASK, name="周报_助手")
    other = await _seed(factory, owner, name="周报100%")
    async with factory() as session:
        row = await session.get(AgentTable, chat.id)
        assert row is not None
        await seed_version(session, row)
        await session.commit()
    client = await harness.login(owner)
    assert await _ids(client, published="true") == [str(chat.id)]
    assert set(await _ids(client, published="false")) == {str(task.id), str(other.id)}
    assert await _ids(client, kind="task") == [str(task.id)]
    # LIKE 的 _ 和 % 按字面匹配
    assert await _ids(client, q="报_") == [str(task.id)]
    assert await _ids(client, q="100%") == [str(other.id)]
    assert await _ids(client, q="  售后 ") == [str(chat.id)]

    first = (await client.get(AGENTS_URL, params={"limit": 2})).json()
    assert (first["total"], first["has_more"], len(first["items"])) == (3, True, 2)
    rest = (
        await client.get(AGENTS_URL, params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    assert rest["has_more"] is False
    seen = [item["id"] for item in first["items"] + rest["items"]]
    assert sorted(seen) == sorted({str(chat.id), str(task.id), str(other.id)})
    published = next(item for item in first["items"] + rest["items"] if item["id"] == str(chat.id))
    assert published["current_version"]["version"] == 1
    assert published["has_unpublished_changes"] is False
    # 解不开的游标，和解得开但排序键不对的游标，都是 400
    forged = encode_cursor(CursorPayload(sort_value="昨天", id="not-a-uuid"))
    for cursor in ("not-a-cursor", forged):
        bad = await client.get(AGENTS_URL, params={"cursor": cursor})
        assert bad.status_code == HTTPStatus.BAD_REQUEST
        assert bad.json()["code"] == "INVALID_CURSOR"


async def test_update_changes_only_given_fields(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    row = await _seed(harness.factory, owner, name="旧名字")
    client = await harness.login(owner)
    url = f"{AGENTS_URL}/{row.id}"
    response = await client.patch(url, json={"name": "新名字"})
    assert response.status_code == HTTPStatus.OK, response.text
    assert (response.json()["name"], response.json()["description"]) == ("新名字", "")
    # 值没变：不写库、不记审计
    same = await client.patch(url, json={"name": "新名字", "description": ""})
    assert same.status_code == HTTPStatus.OK
    rows = await audit_rows(harness.factory, str(row.id))
    assert [(item.action, item.summary["fields"]) for item in rows] == [("agent.update", ["name"])]


async def test_delete_is_soft_and_drops_grants(harness: AgentTestApp) -> None:
    factory = harness.factory
    owner = await create_user(factory, "owner")
    viewer = await create_user(factory, "viewer")
    row = await _seed(factory, owner)
    agent_id = str(row.id)
    await grant(factory, ResourceType.AGENT, agent_id, user_subject(viewer), Level.VIEW)
    viewer_client = await harness.login(viewer)
    assert (await viewer_client.get(f"{AGENTS_URL}/{agent_id}")).status_code == HTTPStatus.OK

    deleted = await (await harness.login(owner)).delete(f"{AGENTS_URL}/{agent_id}")
    assert deleted.status_code == HTTPStatus.NO_CONTENT
    for who in (owner, viewer):
        client = await harness.login(who)
        response = await client.get(f"{AGENTS_URL}/{agent_id}/draft")
        assert response.status_code == HTTPStatus.NOT_FOUND
    async with factory() as session:
        stored = await session.get(AgentTable, row.id)
        assert stored is not None and stored.status == AgentStatus.DELETED.value
        grants = await SqlAlchemyIamStore(session).list_resource_grants(
            ResourceType.AGENT, agent_id
        )
        assert grants == []
    rows = await audit_rows(factory, agent_id)
    assert [item.action for item in rows] == ["agent.delete"]


async def test_manage_any_may_delete_others_agents(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    manager = await create_user(harness.factory, "manager", permissions={"agent.manage_any"})
    row = await _seed(harness.factory, owner)
    client = await harness.login(manager)
    # 基本信息给，详情页据 my_actions 只显示授权和删除；草稿要 view
    viewed = await client.get(f"{AGENTS_URL}/{row.id}")
    assert viewed.status_code == HTTPStatus.OK, viewed.text
    assert viewed.json()["my_actions"] == ["delete", "grant", "transfer"]
    draft = await client.get(f"{AGENTS_URL}/{row.id}/draft")
    assert draft.status_code == HTTPStatus.FORBIDDEN
    deleted = await client.delete(f"{AGENTS_URL}/{row.id}")
    assert deleted.status_code == HTTPStatus.NO_CONTENT
    missing = await client.delete(f"{AGENTS_URL}/{uuid.uuid4()}")
    assert missing.status_code == HTTPStatus.NOT_FOUND
