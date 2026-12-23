"""从仓库装的工具用工具中心原有的接口（真实 PostgreSQL，docs/design/store-v1.md 7.1、7.5、7.6）。
这些接口直接用数据库会话，单测的内存应用跑不了。

- 列表：能按类型筛技能，有更高的正式版时标出来，没启用仓库时不标；绑定弹窗用的列表
  （action=use）里有技能；
- 改设置：超时不能超过包的清单写的上限；换凭据范围时清掉对不上的配置，同函数工具；
- 换连接、同步 409；吊销的不能启用；
- 技能整体绑定：没有 tool_binding_operation 的行，一个智能体能绑几个技能；
- 卸载：版本、操作、绑定、授权和存着的包一起删；线上版本还在用时不删；包删不掉只记日志；卸载以后
  能再装。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.outbox import OutboxEventTable
from app.toolhub.packages.ports import ArchiveUnavailableError
from app.toolhub.tables import ToolBindingOperationTable, ToolBindingTable
from tests.helpers.agent_seed import seed_agent
from tests.helpers.agentpkg import (
    config_schema,
    function_package,
    operation,
    script,
    skill_package,
)
from tests.helpers.knowledge_app import create_user
from tests.helpers.toolhub_admin_app import API, reference
from tests.helpers.toolhub_admin_seed import make_tool
from tests.helpers.toolhub_function_support import SECRET_VALUE
from tests.helpers.toolhub_package_pg import (
    TOOLS,
    PackagePgScene,
    PackageState,
    package_pg_scene,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

UPDATE = "toolhub.tool.update"
DELETE = "toolhub.tool.delete"
VALUES = {"config": {"region": "us"}, "secrets": {"api_key": SECRET_VALUE}}


@pytest.fixture
async def scene(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[PackagePgScene]:
    async with package_pg_scene(pg_session_factory, test_settings) as built:
        yield built


async def _bindings_url(scene: PackagePgScene, owner_id: str | None = None) -> str:
    """新建一个智能体，返回它的绑定接口。"""
    async with scene.factory() as session:
        agent = await seed_agent(session, owner_id=owner_id or scene.user_id)
        await session.commit()
    return f"{API}/agents/{agent.id}/tool-bindings"


async def _bind(scene: PackagePgScene, url: str, tool_id: str, **body: Any) -> dict[str, Any]:
    response = await scene.client.post(url, json={"tool_id": tool_id, **body})
    assert response.status_code == 201, response.text
    out: dict[str, Any] = response.json()
    return out


async def _items(client: httpx.AsyncClient, **params: str) -> dict[str, dict[str, Any]]:
    response = await client.get(TOOLS, params=params)
    assert response.status_code == 200, response.text
    return {item["name"]: item for item in response.json()["items"]}


# ---------------------------------------------------------------- 列表和详情


async def test_packages_in_the_tool_list(scene: PackagePgScene) -> None:
    skill, tools = skill_package("1.0.0"), function_package("1.0.0")
    await scene.installed(skill)
    tools_id = await scene.installed(tools)
    await scene.publish(skill, skill_package("1.1.0"))
    await scene.save(make_tool(name="CRM"))

    listed = await _items(scene.client)

    assert {
        name: (item["type"], item["source"], item["operation_count"], item["update_available"])
        for name, item in listed.items()
    } == {
        "CRM": ("mcp", "manual", 0, False),
        "抖音作品发布": ("skill", "store", 2, True),
        "文本工具": ("function", "store", 1, False),
    }
    assert set(await _items(scene.client, type="skill")) == {"抖音作品发布"}
    detail = (await scene.client.get(f"{TOOLS}/{tools_id}")).json()
    assert (detail["package"]["package_id"], detail["function"]) == (tools.id, None)
    assert (detail["server_origin"], detail["next_sync_at"]) == (None, None)


async def test_no_newer_version_is_marked_without_a_store(scene: PackagePgScene) -> None:
    """仓库关掉以后目录还在库里，但升级不了：列表和详情都不提示有新版本。"""
    old = function_package("1.0.0")
    tool_id = await scene.installed(old)
    await scene.publish(old, function_package("1.1.0"))

    async def shown() -> tuple[bool, str | None]:
        (item,) = (await _items(scene.client)).values()
        detail = (await scene.client.get(f"{TOOLS}/{tool_id}")).json()
        return item["update_available"], detail["package"]["latest_version"]

    assert await shown() == (True, "1.1.0")
    scene.disable_store()
    assert await shown() == (False, None)


async def test_skills_can_be_chosen_in_the_binding_dialog(scene: PackagePgScene) -> None:
    """安装时授了全员「使用」：没有 tool.read 的搭建者看得到它，也能绑到自己的智能体上。"""
    tool_id = await scene.installed(skill_package())
    builder = await create_user(scene.factory, "builder")
    client = await scene.harness.login(builder)

    usable = await _items(client, action="use")

    assert usable["抖音作品发布"]["type"] == "skill"
    assert "use" in usable["抖音作品发布"]["my_actions"]
    url = await _bindings_url(scene, builder.id)
    bound = await client.post(url, json={"tool_id": tool_id})
    assert bound.status_code == 201, bound.text
    assert [item["operation"] for item in bound.json()["operations"]] == ["check_video", "publish"]


# ---------------------------------------------------------------- 改设置


async def test_the_timeout_cannot_exceed_the_manifest(scene: PackagePgScene) -> None:
    package = function_package(permissions={"limits": {"timeoutSeconds": 60}})
    tool_id = await scene.installed(package)

    over = await scene.patch(tool_id, timeout_ms=61_000)
    lower = await scene.patch(tool_id, timeout_ms=5_000)
    back = await scene.patch(tool_id, timeout_ms=60_000)

    problem = over.json()
    assert (over.status_code, problem["code"]) == (400, "PACKAGE_TIMEOUT_EXCEEDED")
    assert problem["detail"] == "最多 60 秒"
    assert [response.json()["timeout_ms"] for response in (lower, back)] == [5_000, 60_000]
    assert await scene.failures() == [(UPDATE, "PACKAGE_TIMEOUT_EXCEEDED")]


async def test_manual_tools_keep_the_general_timeout_range(scene: PackagePgScene) -> None:
    tool = make_tool()
    await scene.save(tool)
    response = await scene.patch(tool.id, timeout_ms=300_000)
    assert (response.status_code, response.json()["timeout_ms"]) == (200, 300_000)


@pytest.mark.parametrize("kind", ["function", "skill"])
async def test_switching_modes_clears_values(scene: PackagePgScene, kind: str) -> None:
    """改成 per_binding 清掉工具上的，改回 shared 清掉各绑定上的。"""
    make, chosen = (
        (function_package, ["count_words"]) if kind == "function" else (skill_package, [])
    )
    tool_id = await scene.installed(make(config=config_schema()))
    etag = (await scene.client.get(f"{TOOLS}/{tool_id}")).json()["etag"]
    saved = await scene.client.put(
        f"{TOOLS}/{tool_id}/package/config", json=VALUES, headers={"If-Match": etag}
    )
    assert saved.status_code == 200, saved.text

    per_binding = await scene.patch(tool_id, credential_mode="per_binding")

    assert per_binding.status_code == 200, per_binding.text
    assert per_binding.json()["package"]["config"] is None
    tool = await scene.tool(tool_id)
    assert (tool.config, tool.secret_enc, tool.secret_hints) == ({}, None, {})
    url = await _bindings_url(scene)
    bound = await _bind(scene, url, tool_id, enabled_operations=chosen, config_override=VALUES)
    assert bound["function_config"]["missing"] == []
    shared = await scene.patch(tool_id, credential_mode="shared")
    assert shared.json()["package"]["config"]["missing"] == ["api_key"]
    (binding,) = await scene.rows(ToolBindingTable)
    assert (binding.config_override, binding.secret_enc, binding.secret_hints) == ({}, None, {})
    first, second = await scene.audits(UPDATE)
    assert first.summary["cleared_tool_config"] == ["api_key", "region"]
    assert second.summary["cleared_binding_credentials"] == 1


async def test_there_is_no_connection_to_change_or_sync(scene: PackagePgScene) -> None:
    tool_id = await scene.installed(skill_package())
    before = await scene.state()
    etag = (await scene.client.get(f"{TOOLS}/{tool_id}")).json()["etag"]
    refused = [
        await scene.client.put(
            f"{TOOLS}/{tool_id}/connection",
            json={"auth": {"kind": "none"}},
            headers={"If-Match": etag},
        ),
        await scene.client.post(f"{TOOLS}/{tool_id}/sync"),
    ]
    codes = [(response.status_code, response.json()["code"]) for response in refused]
    assert codes == [(409, "TOOL_TYPE_MISMATCH")] * 2
    assert await scene.state() == before


async def test_enable_and_disable(scene: PackagePgScene) -> None:
    """装上是停用的；启用以后不排定时同步。"""
    tool_id = await scene.installed(function_package(), enabled=False)
    enabled = (await scene.client.post(f"{TOOLS}/{tool_id}/enable")).json()
    disabled = (await scene.client.post(f"{TOOLS}/{tool_id}/disable")).json()
    assert (enabled["status"], enabled["next_sync_at"]) == ("enabled", None)
    assert (disabled["status"], disabled["affected_agent_count"]) == ("disabled", 0)


# ---------------------------------------------------------------- 技能整体绑定


async def test_skills_are_bound_without_operation_rows(scene: PackagePgScene) -> None:
    """脚本的函数名都一样，不写行也就不会撞上函数名的唯一约束；升级以后新的脚本直接就在。"""
    old = skill_package("1.0.0")
    new = skill_package("1.1.0", scripts=[script(), script("cut_video")])
    other = skill_package(package_id="com.example/poster", displayName="海报制作")
    first, second = await scene.installed(old), await scene.installed(other)
    await scene.publish(old, new)
    url = await _bindings_url(scene)

    for tool_id in (first, second):
        out = await _bind(scene, url, tool_id)
        assert {item["function_name"] for item in out["operations"]} == {"run_skill_script"}

    assert await scene.rows(ToolBindingOperationTable) == []
    assert (await scene.upgrade(first, new)).status_code == 200
    listed = {item["tool"]["id"]: item for item in (await scene.client.get(url)).json()}
    scripts = [item["operation"] for item in listed[first]["operations"]]
    assert scripts == ["check_video", "cut_video"]


# ---------------------------------------------------------------- 卸载


async def test_uninstall_removes_everything(scene: PackagePgScene) -> None:
    old = function_package("1.0.0", operations=[operation(), operation("split_text")])
    new = function_package("1.1.0")
    tool_id = await scene.installed(old)
    await scene.publish(old, new)
    assert (await scene.upgrade(tool_id, new)).status_code == 200
    bound = await _bind(
        scene, await _bindings_url(scene), tool_id, enabled_operations=["count_words"]
    )
    assert len(scene.ports.archives.objects) == 2

    response = await scene.client.delete(f"{TOOLS}/{tool_id}")

    assert response.status_code == 204, response.text
    state = await scene.state()
    assert state == PackageState(topics=state.topics)
    assert await scene.rows(ToolBindingOperationTable) == []
    (audit,) = await scene.audits(DELETE)
    assert (audit.summary["package_id"], audit.summary["version"]) == (new.id, "1.1.0")
    assert (audit.summary["deleted_bindings"], audit.summary["deleted_grants"]) == (1, 1)
    deleted = [
        row.payload for row in await scene.rows(OutboxEventTable) if row.payload.get("deleted")
    ]
    assert [(item["tool_id"], item["binding_ids"]) for item in deleted] == [
        (tool_id, [bound["id"]])
    ]
    again = await scene.install(new)
    assert again.status_code == 201, again.text


async def test_a_package_in_use_is_not_uninstalled(scene: PackagePgScene) -> None:
    package = skill_package()
    tool_id = await scene.installed(package)
    bound = await _bind(scene, await _bindings_url(scene), tool_id)
    (binding,) = await scene.rows(ToolBindingTable)
    scene.references.items = [reference(bound["id"], binding.agent_id)]
    before = await scene.state()

    response = await scene.client.delete(f"{TOOLS}/{tool_id}")

    assert (response.status_code, response.json()["code"]) == (409, "TOOL_IN_USE")
    assert await scene.state() == before
    assert before.archives == await scene.archives(package)
    assert await scene.failures() == [(DELETE, "TOOL_IN_USE")]


async def test_an_archive_that_cannot_be_deleted_is_only_logged(
    scene: PackagePgScene, caplog: pytest.LogCaptureFixture
) -> None:
    """工具已经删了，不因为对象存储出错而报失败。留下的没有版本引用，再装写的是另一个对象。"""
    package = function_package()
    tool_id = await scene.installed(package)
    scene.ports.archives.delete_failure = ArchiveUnavailableError("delete_failed")

    response = await scene.client.delete(f"{TOOLS}/{tool_id}")

    assert response.status_code == 204, response.text
    state = await scene.state()
    assert (state.tools, state.versions) == ({}, {})
    (left,) = state.archives
    assert f"toolhub.package.archive_cleanup_failed: {left}" in caplog.messages
    scene.ports.archives.delete_failure = None
    assert (await scene.install(package)).status_code == 201
    assert list(scene.ports.archives.objects) == [
        *state.archives,
        *await scene.archives(package),
    ]


async def test_deleting_other_tools_does_not_touch_archives(scene: PackagePgScene) -> None:
    package = function_package()
    await scene.installed(package)
    manual = make_tool()
    await scene.save(manual)
    assert (await scene.client.delete(f"{TOOLS}/{manual.id}")).status_code == 204
    assert list(scene.ports.archives.objects) == await scene.archives(package)
    (audit,) = await scene.audits(DELETE)
    assert "package_id" not in audit.summary
