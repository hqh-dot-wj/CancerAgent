"""草稿接口（PG，docs/design/agent-v1.md 第 12.2 节）。

- ETag 由 draft_revision 生成：保存要带 If-Match，缺了 428，过期了 412；两个人同时保存只有一个成功；
- 保存时就拒绝的问题（节点 id 重复、类型不一致、dsl_version 不认识）返回 400，草稿不变；
- 其余问题随响应返回；保存只查资源存在，按发布标准检查时才查使用权；
- 模板里的首尾空白原样保存。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.drafts import draft_etag
from app.agent.dsl import Graph, default_graph
from app.agent.enums import AgentKind
from app.agent.tables import AgentTable
from app.core.config import Settings
from app.iam.permissions import Level, ResourceType
from app.iam.ports import UserRecord
from tests.helpers.agent_app import (
    AGENTS_URL,
    CHAT_MODEL,
    AgentTestApp,
    audit_rows,
    build_agent_app,
    grant,
    graph_with_model,
    install_fake_targets,
    user_subject,
)
from tests.helpers.agent_seed import seed_agent
from tests.helpers.knowledge_app import create_user

pytestmark = pytest.mark.integration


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


async def _seed(harness: AgentTestApp, owner: UserRecord, **kwargs: Any) -> AgentTable:
    async with harness.factory() as session:
        row = await seed_agent(session, owner_id=owner.id, **kwargs)
        await session.commit()
    return row


def _body(graph: Graph | dict[str, Any]) -> dict[str, Any]:
    data = graph.model_dump(mode="json") if isinstance(graph, Graph) else graph
    return {"graph": data}


async def test_etag_guards_every_save(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    editor = await create_user(harness.factory, "editor")
    row = await _seed(harness, owner)
    await grant(harness.factory, ResourceType.AGENT, str(row.id), user_subject(editor), Level.EDIT)
    harness.targets.add(CHAT_MODEL)
    client = await harness.login(editor)
    url = f"{AGENTS_URL}/{row.id}/draft"
    first = await client.get(url)
    etag = first.headers["ETag"]
    assert etag == draft_etag(1)

    missing = await client.put(url, json=_body(graph_with_model()))
    assert missing.status_code == HTTPStatus.PRECONDITION_REQUIRED
    saved = await client.put(url, json=_body(graph_with_model()), headers={"If-Match": etag})
    assert saved.status_code == HTTPStatus.OK, saved.text
    assert saved.json()["revision"] == 2
    assert saved.headers["ETag"] == draft_etag(2)
    assert saved.json()["issues"] == []
    assert saved.json()["has_unpublished_changes"] is True
    stale = await client.put(url, json=_body(graph_with_model()), headers={"If-Match": etag})
    assert stale.status_code == HTTPStatus.PRECONDITION_FAILED
    assert stale.json()["code"] == "ETAG_MISMATCH"

    agent = (await client.get(f"{AGENTS_URL}/{row.id}")).json()
    assert agent["draft_revision"] == 2
    assert agent["draft_updated_by"]["id"] == editor.id
    # 保存草稿很频繁，不记审计
    assert await audit_rows(harness.factory, str(row.id)) == []


async def test_concurrent_saves_only_one_wins(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    row = await _seed(harness, owner)
    url = f"{AGENTS_URL}/{row.id}/draft"
    clients = [await harness.login(owner) for _ in range(2)]
    headers = {"If-Match": draft_etag(1)}
    graphs = [graph_with_model(system_prompt=text) for text in ("甲", "乙")]
    responses = await asyncio.gather(
        *(
            client.put(url, json=_body(graph), headers=headers)
            for client, graph in zip(clients, graphs, strict=True)
        )
    )
    codes = sorted(response.status_code for response in responses)
    assert codes == [HTTPStatus.OK, HTTPStatus.PRECONDITION_FAILED]
    current = await clients[0].get(url)
    assert current.json()["revision"] == 2


async def test_save_rejections_leave_the_draft_alone(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    row = await _seed(harness, owner)
    client = await harness.login(owner)
    url = f"{AGENTS_URL}/{row.id}/draft"
    headers = {"If-Match": draft_etag(1)}

    duplicated = default_graph(AgentKind.CHAT).model_dump(mode="json")
    duplicated["nodes"].append({"id": "answer", "type": "answer", "config": {"text": "x"}})
    response = await client.put(url, json=_body(duplicated), headers=headers)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "GRAPH_INVALID"
    assert [item["code"] for item in response.json()["issues"]] == ["NODE_ID_DUPLICATE"]

    task = await client.put(url, json=_body(default_graph(AgentKind.TASK)), headers=headers)
    assert task.status_code == HTTPStatus.BAD_REQUEST
    assert task.json()["code"] == "AGENT_KIND_MISMATCH"

    future = {**default_graph(AgentKind.CHAT).model_dump(mode="json"), "dsl_version": 2}
    unknown = await client.put(url, json=_body(future), headers=headers)
    assert unknown.status_code == HTTPStatus.BAD_REQUEST
    assert unknown.json()["code"] == "DSL_VERSION_UNSUPPORTED"

    unchanged = await client.get(url)
    assert unchanged.json()["revision"] == 1
    assert unchanged.json()["graph"] == default_graph(AgentKind.CHAT).model_dump(mode="json")


async def test_saving_checks_existence_publish_scope_checks_use(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    row = await _seed(harness, owner, graph=graph_with_model())
    harness.targets.add(CHAT_MODEL)
    client = await harness.login(owner)
    url = f"{AGENTS_URL}/{row.id}/draft"

    async def issues(scope: str) -> list[str]:
        response = await client.get(f"{url}/issues", params={"scope": scope})
        assert response.status_code == HTTPStatus.OK, response.text
        assert response.json()["revision"] == 1
        return [item["code"] for item in response.json()["issues"]]

    assert (await client.get(url)).json()["issues"] == []
    assert await issues("draft") == []
    assert await issues("publish") == ["MODEL_NOT_USABLE"]
    await grant(harness.factory, ResourceType.MODEL, CHAT_MODEL, user_subject(owner), Level.USE)
    assert await issues("publish") == []

    gone = graph_with_model(model="mdl_gone")
    saved = await client.put(url, json=_body(gone), headers={"If-Match": draft_etag(1)})
    assert saved.status_code == HTTPStatus.OK
    assert [item["code"] for item in saved.json()["issues"]] == ["MODEL_NOT_FOUND"]


async def test_template_whitespace_is_kept(harness: AgentTestApp) -> None:
    owner = await create_user(harness.factory, "owner")
    row = await _seed(harness, owner)
    client = await harness.login(owner)
    url = f"{AGENTS_URL}/{row.id}/draft"
    prompt = "  你是售后客服。\n\n回答要简短。  "
    graph = graph_with_model(system_prompt=prompt)
    saved = await client.put(url, json=_body(graph), headers={"If-Match": draft_etag(1)})
    assert saved.status_code == HTTPStatus.OK, saved.text
    stored = (await client.get(url)).json()["graph"]
    agent = next(node for node in stored["nodes"] if node["id"] == "agent")
    assert agent["config"]["system_prompt"] == prompt
