"""绑定与 HTTP 凭据按智能体隔离（不连数据库，docs/design/toolhub-v1.md 第 6、7、9.2 节）。

- 用智能体 A 的路径改、删智能体 B 的绑定或 HTTP 凭据，一律 404，B 的数据不动，也不记审计；
- 列表只列路径里那个智能体的；
- 目标检查把路径里的智能体交给 ToolhubService，凭据是不是这个智能体的由它判断；
- 别人的智能体（没有任何动作）404；只有查看权的不能写（403）；
- 请求体里的 tool_id 绕不过对工具的 use。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from http import HTTPStatus

import pytest

from app.core.config import Settings
from app.toolhub.tables import HttpCredentialTable, ToolBindingTable
from tests.helpers.toolhub_admin_app import API, ToolhubAdminApp, build_toolhub_admin_app
from tests.helpers.toolhub_admin_contract import credential
from tests.helpers.toolhub_admin_seed import make_binding, make_link
from tests.helpers.toolhub_bindings_support import Builder, builder_of, create_body, seed_tool

pytestmark = pytest.mark.security


@dataclass(frozen=True)
class Scene:
    harness: ToolhubAdminApp
    alice: Builder
    bob: Builder
    bob_binding: ToolBindingTable
    bob_credential: HttpCredentialTable


@pytest.fixture
async def scene(test_settings: Settings) -> AsyncIterator[Scene]:
    async with build_toolhub_admin_app(test_settings) as harness:
        tool, _ = seed_tool(harness)
        alice = await builder_of(harness, tool, username="alice")
        bob = await builder_of(harness, tool, username="bob")
        binding = make_binding(tool, bob.agent_id, "crm")
        harness.memory.add_binding(binding, make_link(binding, "search", "crm__search"))
        secret = credential(bob.agent_id, "鲍勃的凭据")
        harness.memory.credentials[secret.id] = secret
        yield Scene(harness, alice, bob, binding, secret)


def _agent_url(agent_id: uuid.UUID, suffix: str) -> str:
    return f"{API}/agents/{agent_id}{suffix}"


async def test_other_agents_bindings_are_not_found(scene: Scene) -> None:
    alice, binding = scene.alice, scene.bob_binding
    url = alice.url(f"/{binding.id}")
    patched = await alice.client.patch(
        url, json={"require_confirmation": True}, headers={"If-Match": '"any"'}
    )
    deleted = await alice.client.delete(url)
    for response in (patched, deleted):
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert response.json()["code"] == "TOOL_BINDING_NOT_FOUND"
    assert binding.id in scene.harness.memory.bindings
    assert binding.require_confirmation is False
    assert binding.version == 1
    assert scene.harness.audit.all_rows() == []


async def test_other_agents_credentials_are_not_found(scene: Scene) -> None:
    alice, secret = scene.alice, scene.bob_credential
    url = _agent_url(alice.agent_id, f"/http-credentials/{secret.id}")
    patched = await alice.client.patch(url, json={"name": "改掉"}, headers={"If-Match": '"any"'})
    deleted = await alice.client.delete(url)
    for response in (patched, deleted):
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert response.json()["code"] == "HTTP_CREDENTIAL_NOT_FOUND"
    assert scene.harness.memory.credentials[secret.id].name == "鲍勃的凭据"


async def test_lists_only_show_the_path_agent(scene: Scene) -> None:
    alice = scene.alice
    assert (await alice.client.get(alice.url())).json() == []
    credentials = await alice.client.get(_agent_url(alice.agent_id, "/http-credentials"))
    assert credentials.json() == []


async def test_target_check_passes_the_path_agent(scene: Scene) -> None:
    alice, secret = scene.alice, scene.bob_credential
    body = {"url": "https://api.example.com/", "credential_id": secret.id}
    response = await alice.client.post(_agent_url(alice.agent_id, "/http-targets/check"), json=body)
    assert response.status_code == HTTPStatus.OK
    assert scene.harness.toolhub.target_checks == [
        ("https://api.example.com/", str(alice.agent_id), secret.id)
    ]


async def test_other_agents_paths_are_hidden(scene: Scene) -> None:
    alice, bob = scene.alice, scene.bob
    tool_id = scene.bob_binding.tool_id
    attempts = [
        await alice.client.get(bob.url()),
        await alice.client.post(
            bob.url(), json={"tool_id": tool_id, "enabled_operations": ["search"]}
        ),
        await alice.client.delete(bob.url(f"/{scene.bob_binding.id}")),
        await alice.client.get(_agent_url(bob.agent_id, "/http-credentials")),
        await alice.client.post(
            _agent_url(bob.agent_id, "/http-targets/check"), json={"url": "https://a.example.com/"}
        ),
    ]
    for response in attempts:
        assert response.status_code == HTTPStatus.NOT_FOUND
    assert scene.harness.toolhub.target_checks == []


async def test_tool_ids_in_the_body_need_use(scene: Scene) -> None:
    harness = scene.harness
    hidden, _ = seed_tool(harness, name="Hidden Tool")
    alice = scene.alice
    response = await alice.client.post(alice.url(), json=create_body(hidden))
    assert response.status_code == HTTPStatus.FORBIDDEN
    assert response.json()["code"] == "TOOL_NOT_USABLE"
    assert all(row.agent_id != alice.agent_id for row in harness.memory.bindings.values())
