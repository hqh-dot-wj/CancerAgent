"""接口上的工具校验（PG，docs/design/agent-v1.md 第 12.3、12.4、13.3 节）。

app.state.toolhub_service 换成替身，看接口把 toolhub 接到了校验上：

- 保存草稿、按发布标准检查、发布、回滚都问 toolhub，问的是这个智能体，按当前操作人
  （回滚是目标版本的发布人）的权限查；
- 保存草稿不报使用权，按发布标准检查时报；
- 发布后快照记下绑定的操作、绑定和凭据的 ID；
- 回滚时目标版本用到的工具已被吊销：400 GRAPH_INVALID，当前版本不变。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import service
from app.agent.drafts import draft_etag
from app.agent.dsl import Graph
from app.core.config import Settings
from app.iam.permissions import EVERYONE, Level, ResourceType
from app.iam.principal import Principal
from app.model_hub.domain import ModelCapability
from app.toolhub.service import (
    BindingIssue,
    HttpCall,
    HttpCallResult,
    OperationDescriptor,
    SkillDescriptor,
    ToolCallContext,
    ToolCallResult,
)
from tests.helpers.agent_app import (
    AGENTS_URL,
    CHAT_MODEL,
    AgentTestApp,
    build_agent_app,
    grant,
    graph_with_model,
    install_fake_targets,
)
from tests.helpers.agent_seed import seed_agent
from tests.helpers.knowledge_app import create_user

pytestmark = pytest.mark.integration

TIMEOUT_MS = 30000
Ref = tuple[str, str | None]


@dataclass
class Toolhub:
    """toolhub 替身：describe 按 bindings 给出操作，check_bindings 按 (绑定, 操作) 给问题码。

    asked 记下每次调用的 (方法, agent_id, 按谁的权限)。
    """

    bindings: dict[str, tuple[OperationDescriptor, ...]] = field(default_factory=dict)
    codes: dict[Ref, str] = field(default_factory=dict)
    asked: list[tuple[str, str | None, str | None]] = field(default_factory=list)

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        self.asked.append(("describe", agent_id, None))
        return {key: self.bindings[key] for key in binding_ids if key in self.bindings}

    async def describe_skills(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, SkillDescriptor]:
        return {}

    async def check_bindings(
        self, agent_id: str, refs: Sequence[Ref], principal: Principal
    ) -> list[BindingIssue]:
        self.asked.append(("check", agent_id, principal.user_id))
        return [BindingIssue(b, o, self.codes[(b, o)]) for b, o in refs if (b, o) in self.codes]

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        self.asked.append(("http", agent_id, None))
        return None

    async def call_operation(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        raise AssertionError("校验不调用工具")

    async def http_request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult:
        raise AssertionError("校验不发请求")


def _op(binding_id: str, name: str) -> OperationDescriptor:
    return OperationDescriptor(
        binding_id=binding_id,
        operation=name,
        function_name=f"{binding_id}__{name}",
        title=name,
        description="",
        input_schema={"type": "object", "properties": {}},
        output_schema=None,
        side_effect=name == "send",
        requires_confirmation=name == "send",
        timeout_ms=TIMEOUT_MS,
    )


def _with_tools(*binding_ids: str) -> Graph:
    """智能体节点绑了 binding_ids，后面接一个工具节点和一个 HTTP 请求节点，再到回复。"""
    data = graph_with_model(tool_binding_ids=list(binding_ids)).model_dump(mode="json")
    tail = next(edge for edge in data["edges"] if edge["target"] == "answer")
    tail["target"] = "t1"
    data["nodes"] += [
        {"id": "t1", "type": "tool", "config": {"binding_id": "b_mail", "operation": "send"}},
        {
            "id": "h1",
            "type": "http_request",
            "config": {
                "url": "https://api.example.com/v1/{{#start.query#}}",
                "auth": {"kind": "credential", "credential_id": "hcred_1"},
            },
        },
    ]
    data["edges"] += [
        {"source": "t1", "source_handle": "out", "target": "h1"},
        {"source": "h1", "source_handle": "out", "target": "answer"},
    ]
    return Graph.model_validate(data)


@pytest.fixture
async def harness(
    pg_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AgentTestApp, Toolhub]]:
    app = build_agent_app(pg_session_factory, settings=test_settings)
    app.targets = install_fake_targets(monkeypatch)
    app.targets.add(CHAT_MODEL, capabilities={ModelCapability.TOOL_CALL})
    toolhub = Toolhub(bindings={"b_mail": (_op("b_mail", "send"), _op("b_mail", "draft"))})
    app.app.state.toolhub_service = toolhub
    await grant(pg_session_factory, ResourceType.MODEL, CHAT_MODEL, EVERYONE, Level.USE)
    try:
        yield app, toolhub
    finally:
        await app.aclose()


async def _seed(harness: AgentTestApp, owner_id: str) -> str:
    async with harness.factory() as session:
        row = await seed_agent(session, owner_id=owner_id, graph=graph_with_model())
        await session.commit()
    return str(row.id)


async def _save(client: Any, url: str, graph: Graph, revision: int) -> Any:
    response = await client.put(
        f"{url}/draft",
        json={"graph": graph.model_dump(mode="json")},
        headers={"If-Match": draft_etag(revision)},
    )
    assert response.status_code == HTTPStatus.OK, response.text
    return response.json()


async def _publish(client: Any, url: str, revision: int) -> Any:
    return await client.post(
        f"{url}/publish", json={"note": ""}, headers={"If-Match": draft_etag(revision)}
    )


def _codes(issues: list[dict[str, Any]]) -> list[tuple[str, str | None, str | None]]:
    return [(item["code"], item["node_id"], item["path"]) for item in issues]


async def test_saving_and_publishing_ask_toolhub_about_this_agent(
    harness: tuple[AgentTestApp, Toolhub],
) -> None:
    app, toolhub = harness
    owner = await create_user(app.factory, "owner")
    agent_id = await _seed(app, owner.id)
    url = f"{AGENTS_URL}/{agent_id}"
    client = await app.login(owner)
    toolhub.codes = {
        ("b_gone", None): "TOOL_BINDING_NOT_FOUND",
        ("b_mail", "send"): "TOOL_NOT_USABLE",
    }

    saved = await _save(client, url, _with_tools("b_mail", "b_gone"), revision=1)
    gone = ("TOOL_BINDING_NOT_FOUND", "agent", "/config/tool_binding_ids/1")
    # 保存草稿不报使用权
    assert _codes(saved["issues"]) == [gone]
    checked = await client.get(f"{url}/draft/issues", params={"scope": "publish"})
    assert _codes(checked.json()["issues"]) == [
        gone,
        ("TOOL_NOT_USABLE", "t1", "/config/binding_id"),
    ]
    assert {(agent, who) for _, agent, who in toolhub.asked} <= {
        (agent_id, owner.id),
        (agent_id, None),
    }

    toolhub.codes = {}
    assert (await _save(client, url, _with_tools("b_mail"), revision=2))["issues"] == []
    published = await _publish(client, url, revision=3)
    assert published.status_code == HTTPStatus.CREATED, published.text
    async with app.factory() as session:
        live = await service.load_published_snapshot(session, agent_id)
    assert live.snapshot.model_dump(mode="json")["bindings"] == {
        "b_mail": {
            "operations": [
                {
                    "operation": "send",
                    "function_name": "b_mail__send",
                    "requires_confirmation": True,
                },
                {
                    "operation": "draft",
                    "function_name": "b_mail__draft",
                    "requires_confirmation": False,
                },
            ]
        }
    }
    assert live.snapshot.resources.bindings == ["b_mail"]
    assert live.snapshot.resources.http_credentials == ["hcred_1"]


async def test_rollback_rechecks_tools_with_the_publishers_rights(
    harness: tuple[AgentTestApp, Toolhub],
) -> None:
    app, toolhub = harness
    owner = await create_user(app.factory, "owner")
    agent_id = await _seed(app, owner.id)
    url = f"{AGENTS_URL}/{agent_id}"
    client = await app.login(owner)
    await _save(client, url, _with_tools("b_mail"), revision=1)
    first = await _publish(client, url, revision=2)
    assert first.status_code == HTTPStatus.CREATED, first.text
    await _save(client, url, graph_with_model(), revision=2)
    assert (await _publish(client, url, revision=3)).status_code == HTTPStatus.CREATED

    toolhub.asked.clear()
    toolhub.codes = {("b_mail", None): "TOOL_REVOKED"}
    rolled = await client.post(f"{url}/rollback", json={"version_id": first.json()["id"]})
    assert rolled.status_code == HTTPStatus.BAD_REQUEST, rolled.text
    assert rolled.json()["code"] == "GRAPH_INVALID"
    assert _codes(rolled.json()["issues"]) == [
        ("TOOL_REVOKED", "agent", "/config/tool_binding_ids/0")
    ]
    assert ("check", agent_id, owner.id) in toolhub.asked
    async with app.factory() as session:
        assert (await service.load_published_snapshot(session, agent_id)).version == 2
