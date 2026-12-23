"""函数工具的仓储、发布与回滚、库里的约束，以及工具、绑定接口里函数工具的部分（真实 PostgreSQL）。

docs/design/executor-v1.md 10.1、10.2、10.4、10.7：
- SQL 实现过函数工具仓储的行为契约（tests/helpers/toolhub_function_contract.py）；
- 发布、回滚在同一个事务里写版本、工具、操作、outbox 和审计：中途出错一样都不留；
- CHECK：函数工具没有地址和认证、MCP 工具没有配置、per_binding 的函数工具上没有工具级的值、
  没发布过就没有必填项、密钥和提示成对、版本号不重复；
- 走会话的那几条路（toolhub-v1.md 9.2）：列表按类型筛选、详情、改 credential_mode 时清掉值、
  启停、删除（连同草稿、版本）、换连接和同步 409；
- per_binding 的函数工具的绑定：config 存进 config_override，secrets 加密存放。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.core.outbox import OutboxEventTable
from app.toolhub.admin import function_publish
from app.toolhub.admin.context import SqlAdminStores
from app.toolhub.enums import CredentialMode
from app.toolhub.execution.secrets import (
    SecretColumn,
    decrypt_secret,
    function_secret_values,
)
from app.toolhub.function_tables import ToolFunctionDraftTable, ToolFunctionVersionTable
from app.toolhub.repo.bindings import clear_binding_credentials
from app.toolhub.tables import InstalledToolTable, ToolBindingTable, ToolOperationTable
from tests.helpers.agent_app import AgentTestApp
from tests.helpers.agent_seed import seed_agent
from tests.helpers.knowledge_app import create_user
from tests.helpers.toolhub_admin_app import API, CIPHER
from tests.helpers.toolhub_admin_seed import make_binding, make_tool
from tests.helpers.toolhub_function_contract import CONTRACT, ContractCase
from tests.helpers.toolhub_function_support import (
    SECRET_VALUE,
    FakeFunctionExecutor,
    analyzed,
    function_tool,
    function_version,
    parameter,
    secret_config_schema,
)
from tests.helpers.toolhub_pg_app import build_toolhub_pg_app

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

TOOLS = f"{API}/tools"
MANAGE = ("tool.read", "tool.manage")
OPERATIONS_TOPIC = "toolhub.operations.changed"


# ---------------------------------------------------------------- 仓储契约


class SqlHarness:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.stores = SqlAdminStores(session)

    async def seed(self, *rows: object) -> None:
        self.session.add_all(rows)
        await self.session.flush()


@pytest.mark.parametrize("case", CONTRACT, ids=lambda case: case.__name__)
async def test_sql_function_store(case: ContractCase, pg_session: AsyncSession) -> None:
    await case(SqlHarness(pg_session))


# ---------------------------------------------------------------- 库里的约束


async def _rejected(session: AsyncSession, row: object, constraint: str) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        async with session.begin_nested():
            session.add(row)
            await session.flush()


@pytest.mark.parametrize(
    ("columns", "constraint"),
    [
        ({"server_origin": "https://mcp.example.com:443"}, "ck_installed_tool_function_tool"),
        ({"auth_kind": "bearer"}, "ck_installed_tool_function_tool"),
        (
            {"credential_mode": CredentialMode.PER_BINDING.value, "config": {"region": "us"}},
            "ck_installed_tool_function_tool",
        ),
        ({"required_config": ["api_key"]}, "ck_installed_tool_function_tool"),
        ({"secret_hints": {"api_key": "test…01"}}, "ck_installed_tool_secret_hint"),
    ],
)
async def test_function_tool_checks(
    pg_session: AsyncSession, columns: dict[str, Any], constraint: str
) -> None:
    await _rejected(pg_session, function_tool(**columns), constraint)


async def test_mcp_tools_have_no_function_columns(pg_session: AsyncSession) -> None:
    await _rejected(
        pg_session, make_tool(config={"region": "us"}), "ck_installed_tool_mcp_function_columns"
    )
    await _rejected(
        pg_session, make_tool(current_version_id="fnv_x"), "ck_installed_tool_mcp_function_columns"
    )


async def test_version_and_binding_checks(pg_session: AsyncSession) -> None:
    tool = function_tool()
    pg_session.add(tool)
    await pg_session.flush()
    pg_session.add(function_version(tool, 1))
    await pg_session.flush()
    await _rejected(pg_session, function_version(tool, 1), "uq_tool_function_version_tool_number")
    await _rejected(pg_session, function_version(tool, 0), "ck_tool_function_version_number")
    binding = make_binding(tool, uuid.uuid4(), "upper", secret_hints={"api_key": "test…01"})
    await _rejected(pg_session, binding, "ck_tool_binding_secret_hint")


async def test_clear_binding_credentials_also_clears_function_config(
    pg_session: AsyncSession,
) -> None:
    tool = function_tool(credential_mode=CredentialMode.PER_BINDING.value)
    agent_id = uuid.uuid4()
    configured = make_binding(tool, agent_id, "a", config_override={"region": "us"})
    sealed = make_binding(
        tool, agent_id, "b", secret_enc="v1:x", secret_hints={"api_key": "test…01"}
    )
    plain = make_binding(tool, agent_id, "c")
    pg_session.add(tool)
    await pg_session.flush()
    pg_session.add_all([configured, sealed, plain])
    await pg_session.flush()
    cleared = await clear_binding_credentials(pg_session, tool.id)
    assert sorted(cleared) == sorted([(configured.id, agent_id), (sealed.id, agent_id)])
    for row in (configured, sealed, plain):
        await pg_session.refresh(row)
    assert (configured.config_override, configured.version) == ({}, 2)
    assert (sealed.secret_enc, sealed.secret_hints, sealed.version) == (None, {}, 2)
    assert plain.version == 1


# ---------------------------------------------------------------- 接口


@dataclass
class Scene:
    harness: AgentTestApp
    factory: Factory
    client: httpx.AsyncClient
    executor: FakeFunctionExecutor
    user_id: str


@pytest.fixture
async def scene(pg_session_factory: Factory, test_settings: Settings) -> AsyncIterator[Scene]:
    harness, _ = build_toolhub_pg_app(pg_session_factory, test_settings)
    executor = FakeFunctionExecutor()
    harness.app.state.toolhub_functions = executor
    user = await create_user(pg_session_factory, "function-admin", permissions=MANAGE)
    client = await harness.login(user)
    try:
        yield Scene(harness, pg_session_factory, client, executor, user.id)
    finally:
        await harness.aclose()


async def _create(scene: Scene, *, config_schema: dict[str, Any] | None = None) -> str:
    """新建一个函数工具；给了 config_schema 时写进草稿。"""
    created = await scene.client.post(f"{TOOLS}/functions", json={"name": "大写"})
    assert created.status_code == HTTPStatus.CREATED, created.text
    tool_id: str = created.json()["id"]
    if config_schema is not None:
        draft = (await scene.client.get(f"{TOOLS}/{tool_id}/function")).json()
        body = {key: draft[key] for key in ("operation", "description", "source", "input_schema")}
        body["config_schema"] = config_schema
        response = await scene.client.put(
            f"{TOOLS}/{tool_id}/function", json=body, headers={"If-Match": draft["etag"]}
        )
        assert response.status_code == HTTPStatus.OK, response.text
    return tool_id


async def _publish(scene: Scene, tool_id: str) -> httpx.Response:
    etag = (await scene.client.get(f"{TOOLS}/{tool_id}/function")).json()["etag"]
    return await scene.client.post(
        f"{TOOLS}/{tool_id}/function/publish", json={}, headers={"If-Match": etag}
    )


async def _tool_etag(scene: Scene, tool_id: str) -> str:
    return str((await scene.client.get(f"{TOOLS}/{tool_id}")).json()["etag"])


async def _rows(scene: Scene, tool_id: str) -> dict[str, Any]:
    async with scene.factory() as session:
        tool = await session.get(InstalledToolTable, tool_id)
        versions = await session.scalars(
            select(ToolFunctionVersionTable).where(ToolFunctionVersionTable.tool_id == tool_id)
        )
        operations = await session.scalars(
            select(ToolOperationTable).where(ToolOperationTable.tool_id == tool_id)
        )
        events = await session.scalars(
            select(OutboxEventTable).where(
                OutboxEventTable.topic == OPERATIONS_TOPIC,
                OutboxEventTable.payload["tool_id"].astext == tool_id,
            )
        )
        audits = await session.scalars(
            select(AuditLogTable.action)
            .where(AuditLogTable.resource_id == tool_id)
            .order_by(AuditLogTable.at, AuditLogTable.id)
        )
        return {
            "tool": tool,
            "versions": sorted(row.number for row in versions),
            "operations": list(operations),
            "events": [row.payload for row in events],
            "audits": list(audits),
        }


async def test_publish_and_rollback_write_everything_together(scene: Scene) -> None:
    tool_id = await _create(scene, config_schema=secret_config_schema())
    first = await _publish(scene, tool_id)
    assert first.status_code == HTTPStatus.OK, first.text
    rows = await _rows(scene, tool_id)
    assert rows["tool"].current_version_id == first.json()["id"]
    assert rows["tool"].required_config == ["api_key"]
    assert rows["versions"] == [1]
    (operation,) = rows["operations"]
    assert (operation.name, operation.review_status, operation.side_effect_source) == (
        "run",
        "approved",
        "admin",
    )
    assert rows["events"] == [
        {"tool_id": tool_id, "operations": [{"name": "run", "review_status": "approved"}]}
    ]
    assert "toolhub.function.publish" in rows["audits"]
    # 第二版换掉说明，再回滚到第一版
    draft = (await scene.client.get(f"{TOOLS}/{tool_id}/function")).json()
    body = {key: draft[key] for key in ("operation", "source", "input_schema", "config_schema")}
    body["description"] = "第二版"
    await scene.client.put(
        f"{TOOLS}/{tool_id}/function", json=body, headers={"If-Match": draft["etag"]}
    )
    second = await _publish(scene, tool_id)
    assert second.json()["number"] == 2
    url = f"{TOOLS}/{tool_id}/function/versions/{first.json()['id']}/activate"
    activated = await scene.client.post(url)
    assert activated.status_code == HTTPStatus.OK, activated.text
    rows = await _rows(scene, tool_id)
    assert rows["tool"].current_version_id == first.json()["id"]
    assert rows["versions"] == [1, 2]
    (operation,) = rows["operations"]
    assert operation.current_definition["description"] == "把文本转成大写。"
    assert len(rows["events"]) == len(("publish", "publish", "activate"))
    assert "toolhub.function.activate" in rows["audits"]


async def test_a_failure_midway_leaves_nothing_behind(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool_id = await _create(scene)

    def boom(version: ToolFunctionVersionTable) -> dict[str, Any]:
        raise RuntimeError("审计摘要出错")

    monkeypatch.setattr(function_publish, "_version_summary", boom)
    response = await _publish(scene, tool_id)
    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    rows = await _rows(scene, tool_id)
    assert (rows["tool"].current_version_id, rows["tool"].version) == (None, 1)
    assert (rows["versions"], rows["operations"], rows["events"]) == ([], [], [])


async def test_signature_mismatch_is_rejected_and_audited(scene: Scene) -> None:
    tool_id = await _create(scene)
    scene.executor.analysis = analyzed(parameter("message", schema={"type": "string"}))
    response = await _publish(scene, tool_id)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "FUNCTION_SIGNATURE_MISMATCH"
    rows = await _rows(scene, tool_id)
    assert rows["versions"] == []
    assert rows["audits"].count("toolhub.function.publish") == 1


async def test_list_and_detail_show_function_tools(scene: Scene) -> None:
    tool_id = await _create(scene, config_schema=secret_config_schema())
    await _publish(scene, tool_id)
    async with scene.factory() as session:
        session.add(make_tool(name="CRM"))
        await session.commit()
    listed = await scene.client.get(TOOLS, params={"type": "function"})
    assert listed.status_code == HTTPStatus.OK, listed.text
    (item,) = listed.json()["items"]
    assert (item["id"], item["type"], item["operation_count"]) == (tool_id, "function", 1)
    detail = (await scene.client.get(f"{TOOLS}/{tool_id}")).json()
    assert (detail["function"]["current_version_number"], detail["function"]["operation"]) == (
        1,
        "run",
    )
    assert detail["function"]["config"]["missing"] == ["api_key"]
    assert detail["function"]["config"]["config_schema"] == secret_config_schema()
    assert (detail["server_origin"], detail["server_url_hint"]) == (None, None)


async def test_enable_delete_connection_and_sync(scene: Scene) -> None:
    tool_id = await _create(scene)
    await _publish(scene, tool_id)
    etag = await _tool_etag(scene, tool_id)
    disabled = await scene.client.post(f"{TOOLS}/{tool_id}/disable", headers={"If-Match": etag})
    assert disabled.status_code == HTTPStatus.OK, disabled.text
    enabled = await scene.client.post(
        f"{TOOLS}/{tool_id}/enable", headers={"If-Match": disabled.json()["etag"]}
    )
    assert enabled.status_code == HTTPStatus.OK, enabled.text
    assert enabled.json()["next_sync_at"] is None
    connection = await scene.client.put(
        f"{TOOLS}/{tool_id}/connection",
        json={"auth": {"kind": "none"}},
        headers={"If-Match": enabled.json()["etag"]},
    )
    assert connection.status_code == HTTPStatus.CONFLICT
    assert connection.json()["code"] == "TOOL_TYPE_MISMATCH"
    sync = await scene.client.post(f"{TOOLS}/{tool_id}/sync")
    assert sync.status_code == HTTPStatus.CONFLICT
    assert sync.json()["code"] == "TOOL_TYPE_MISMATCH"
    deleted = await scene.client.delete(
        f"{TOOLS}/{tool_id}", headers={"If-Match": enabled.json()["etag"]}
    )
    assert deleted.status_code == HTTPStatus.NO_CONTENT, deleted.text
    async with scene.factory() as session:
        assert await session.get(InstalledToolTable, tool_id) is None
        assert await session.get(ToolFunctionDraftTable, tool_id) is None
        count = select(func.count()).where(ToolFunctionVersionTable.tool_id == tool_id)
        assert await session.scalar(count) == 0


async def _set_mode(scene: Scene, tool_id: str, mode: str) -> dict[str, Any]:
    etag = await _tool_etag(scene, tool_id)
    response = await scene.client.patch(
        f"{TOOLS}/{tool_id}", json={"credential_mode": mode}, headers={"If-Match": etag}
    )
    assert response.status_code == HTTPStatus.OK, response.text
    body: dict[str, Any] = response.json()
    return body


async def _last_summary(scene: Scene, tool_id: str) -> dict[str, Any]:
    stmt = (
        select(AuditLogTable.summary)
        .where(AuditLogTable.resource_id == tool_id, AuditLogTable.action == "toolhub.tool.update")
        .order_by(AuditLogTable.at.desc(), AuditLogTable.id.desc())
    )
    async with scene.factory() as session:
        summary = (await session.scalars(stmt)).first()
    assert summary is not None
    return summary


async def test_function_tools_switch_modes_back_and_forth(scene: Scene) -> None:
    """函数工具的 auth_kind 恒为 none，照样能在 shared 和 per_binding 之间来回切（none 拒绝
    per_binding 只对 MCP 工具）。"""
    tool_id = await _create(scene)
    for mode in ("per_binding", "shared", "per_binding"):
        out = await _set_mode(scene, tool_id, mode)
        assert (out["credential_mode"], out["auth"]["kind"]) == (mode, "none")
        summary = await _last_summary(scene, tool_id)
        assert "cleared_tool_config" not in summary
        assert "cleared_binding_credentials" not in summary


async def test_switching_modes_clears_values(scene: Scene) -> None:
    tool_id = await _create(scene, config_schema=secret_config_schema())
    await _publish(scene, tool_id)
    config = {"config": {"region": "us"}, "secrets": {"api_key": SECRET_VALUE}}
    etag = await _tool_etag(scene, tool_id)
    saved = await scene.client.put(
        f"{TOOLS}/{tool_id}/function/config", json=config, headers={"If-Match": etag}
    )
    assert saved.status_code == HTTPStatus.OK, saved.text
    # shared → per_binding：工具级的值清掉
    per_binding = await _set_mode(scene, tool_id, CredentialMode.PER_BINDING.value)
    assert per_binding["function"]["config"] is None
    summary = await _last_summary(scene, tool_id)
    assert summary["cleared_tool_config"] == ["api_key", "region"]
    assert SECRET_VALUE not in str(summary)
    async with scene.factory() as session:
        tool = await session.get(InstalledToolTable, tool_id)
        assert tool is not None
        assert (tool.config, tool.secret_enc, tool.secret_hints) == ({}, None, {})
        agent = await seed_agent(session, owner_id=scene.user_id)
        await session.commit()
    # per_binding 的绑定自带配置
    body = {
        "tool_id": tool_id,
        "enabled_operations": ["run"],
        "config_override": {"config": {"region": "eu"}, "secrets": {"api_key": SECRET_VALUE}},
    }
    created = await scene.client.post(f"{API}/agents/{agent.id}/tool-bindings", json=body)
    assert created.status_code == HTTPStatus.CREATED, created.text
    binding_id = created.json()["id"]
    async with scene.factory() as session:
        row = await session.get(ToolBindingTable, binding_id)
        assert row is not None
        assert row.config_override == {"region": "eu"}
        assert row.secret_enc is not None
        plain = decrypt_secret(CIPHER, SecretColumn.BINDING_CREDENTIAL, binding_id, row.secret_enc)
        assert function_secret_values(plain) == {"api_key": SECRET_VALUE}
    # per_binding → shared：各绑定自带的值清掉
    await _set_mode(scene, tool_id, CredentialMode.SHARED.value)
    assert (await _last_summary(scene, tool_id))["cleared_binding_credentials"] == 1
    async with scene.factory() as session:
        row = await session.get(ToolBindingTable, binding_id)
        assert row is not None
        assert (row.config_override, row.secret_enc, row.secret_hints) == ({}, None, {})
