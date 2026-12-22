"""工具中心后台的仓储与接口（真实 PostgreSQL，docs/design/toolhub-v1.md 第 2、3.5、7、9.2 节）。

- 行为契约：SQL 仓储过 tests/helpers/toolhub_admin_contract.py 的同一套（排序、只认本智能体、
  唯一约束按约束名转成 409 且保存点回滚后会话还能用、删绑定级联删它的操作）；
- 库里的约束：同一个智能体的函数名唯一；clear_binding_credentials 只清这个工具、带凭据的绑定；
- 接口走真实库：新建、修改、删除绑定连同审计；同一个 ETag 的两个并发修改只有一个成功（412）；
  并发新建不超过 20 个；幂等新建只落一次库；复核写入的状态满足表上的 CHECK；
  HTTP 凭据改名撞名、白名单重复由唯一约束挡住并转成 409。

并发用 tests/helpers/pg_race.py 的闸门：闸门事务先占住智能体的咨询锁，两个请求都卡在锁上再开闸。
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
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.iam.permissions import Level, ResourceType
from app.iam.ports import UserRecord
from app.toolhub.admin.context import SqlAdminStores
from app.toolhub.enums import CredentialMode, ReviewStatus
from app.toolhub.execution.secrets import SecretColumn, decrypt_secret
from app.toolhub.repo.bindings import SqlBindingStore, clear_binding_credentials
from app.toolhub.tables import (
    BINDINGS_PER_AGENT_MAX,
    HttpCredentialTable,
    InstalledToolTable,
    ToolBindingOperationTable,
    ToolBindingTable,
    ToolOperationTable,
)
from tests.helpers.agent_app import AgentTestApp, audit_rows, grant, user_subject
from tests.helpers.agent_seed import seed_agent
from tests.helpers.knowledge_app import create_user
from tests.helpers.pg_race import race_behind
from tests.helpers.toolhub_admin_app import (
    API,
    CIPHER,
    FakeReferences,
    reference,
)
from tests.helpers.toolhub_admin_contract import CONTRACT, ContractCase
from tests.helpers.toolhub_admin_seed import make_binding, make_link, make_operation, make_tool
from tests.helpers.toolhub_pg_app import build_toolhub_pg_app

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

TOKEN = "tok-live-0123456789"


class SqlHarness:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.stores = SqlAdminStores(session)

    async def seed(self, *rows: object) -> None:
        self.session.add_all(rows)
        await self.session.flush()


@pytest.mark.parametrize("case", CONTRACT, ids=lambda case: case.__name__)
async def test_sql_stores(case: ContractCase, pg_session: AsyncSession) -> None:
    await case(SqlHarness(pg_session))


# ---------------------------------------------------------------- 库里的约束


async def test_function_names_are_unique_per_agent(pg_session: AsyncSession) -> None:
    tool = make_tool()
    agent_id = uuid.uuid4()
    first, second = make_binding(tool, agent_id, "a"), make_binding(tool, agent_id, "b")
    harness = SqlHarness(pg_session)
    await harness.seed(tool)
    await harness.seed(first, second)
    await harness.seed(make_link(first, "search", "shared__name"))
    with pytest.raises(IntegrityError, match="uq_tool_binding_operation_agent_function"):
        async with pg_session.begin_nested():
            await harness.seed(make_link(second, "search", "shared__name"))
    # 别的智能体可以有同名的函数
    other = make_binding(tool, uuid.uuid4(), "a")
    await harness.seed(other)
    await harness.seed(make_link(other, "search", "shared__name"))


async def test_clear_binding_credentials(pg_session: AsyncSession) -> None:
    tool = make_tool(credential_mode=CredentialMode.PER_BINDING.value)
    other_tool = make_tool()
    agent_id = uuid.uuid4()
    with_secret = make_binding(tool, agent_id, "a", secret_enc="v1:x", secret_hint="Bearer x")
    without = make_binding(tool, agent_id, "b")
    elsewhere = make_binding(other_tool, agent_id, "c", secret_enc="v1:y", secret_hint="Bearer y")
    harness = SqlHarness(pg_session)
    await harness.seed(tool, other_tool)
    await harness.seed(with_secret, without, elsewhere)
    cleared = await clear_binding_credentials(pg_session, tool.id)
    assert cleared == [(with_secret.id, agent_id)]
    rows = {row.id: row for row in (await pg_session.execute(select(ToolBindingTable))).scalars()}
    await pg_session.refresh(rows[with_secret.id])
    assert (rows[with_secret.id].secret_enc, rows[with_secret.id].version) == (None, 2)
    assert rows[elsewhere.id].secret_enc == "v1:y"


# ---------------------------------------------------------------- 接口


@dataclass
class Scene:
    app: AgentTestApp
    factory: Factory
    references: FakeReferences
    user: UserRecord
    client: httpx.AsyncClient
    agent_id: uuid.UUID
    tool: InstalledToolTable

    def url(self, suffix: str = "") -> str:
        return f"{API}/agents/{self.agent_id}/tool-bindings{suffix}"


async def _seed_tool(factory: Factory, **columns: Any) -> InstalledToolTable:
    async with factory() as session:
        tool = make_tool(name=f"CRM {uuid.uuid4().hex[:6]}", **columns)
        session.add(tool)
        await session.flush()
        session.add_all(
            [
                make_operation(tool, "search", position=0),
                make_operation(tool, "update", position=1),
                make_operation(tool, "create", position=2, status=ReviewStatus.PENDING),
            ]
        )
        await session.commit()
    return tool


@pytest.fixture
async def scene(pg_session_factory: Factory, test_settings: Settings) -> AsyncIterator[Scene]:
    harness, references = build_toolhub_pg_app(pg_session_factory, test_settings)
    user = await create_user(pg_session_factory, "builder")
    async with pg_session_factory() as session:
        agent = await seed_agent(session, owner_id=user.id)
        await session.commit()
    tool = await _seed_tool(pg_session_factory)
    await grant(pg_session_factory, ResourceType.TOOL, tool.id, user_subject(user), Level.USE)
    client = await harness.login(user)
    try:
        yield Scene(harness, pg_session_factory, references, user, client, agent.id, tool)
    finally:
        await harness.aclose()


async def _count(factory: Factory, table: type[Any], **where: Any) -> int:
    stmt = select(func.count()).select_from(table)
    for column, value in where.items():
        stmt = stmt.where(getattr(table, column) == value)
    async with factory() as session:
        return int((await session.execute(stmt)).scalar_one())


async def test_binding_lifecycle(scene: Scene) -> None:
    created = await scene.client.post(
        scene.url(), json={"tool_id": scene.tool.id, "enabled_operations": ["search"]}
    )
    assert created.status_code == HTTPStatus.CREATED, created.text
    out = created.json()
    headers = {"If-Match": out["etag"]}
    body = {"enabled_operations": ["search", "update"], "rate_limit_per_minute": 30}
    patched = await scene.client.patch(scene.url(f"/{out['id']}"), json=body, headers=headers)
    assert patched.status_code == HTTPStatus.OK, patched.text
    assert [op["function_name"] for op in patched.json()["operations"]] == [
        f"{out['alias']}__search",
        f"{out['alias']}__update",
    ]
    listed = (await scene.client.get(scene.url())).json()
    assert [item["etag"] for item in listed] == [patched.json()["etag"]]
    deleted = await scene.client.delete(scene.url(f"/{out['id']}"))
    assert deleted.status_code == HTTPStatus.NO_CONTENT
    assert await _count(scene.factory, ToolBindingOperationTable, binding_id=out["id"]) == 0
    actions = [row.action for row in await audit_rows(scene.factory, str(scene.agent_id))]
    assert actions == [
        "toolhub.binding.create",
        "toolhub.binding.update",
        "toolhub.binding.delete",
    ]


async def test_in_use_binding_is_kept(scene: Scene) -> None:
    out = (
        await scene.client.post(
            scene.url(), json={"tool_id": scene.tool.id, "enabled_operations": ["search"]}
        )
    ).json()
    scene.references.items = [reference(out["id"], scene.agent_id)]
    response = await scene.client.delete(scene.url(f"/{out['id']}"))
    assert response.status_code == HTTPStatus.CONFLICT
    assert await _count(scene.factory, ToolBindingTable, id=out["id"]) == 1
    rows = await audit_rows(scene.factory, str(scene.agent_id))
    assert [(row.action, row.outcome, row.error_code) for row in rows][-1] == (
        "toolhub.binding.delete",
        "failure",
        "TOOL_BINDING_IN_USE",
    )


async def test_concurrent_updates_with_one_etag(scene: Scene, pg_engine: AsyncEngine) -> None:
    out = (
        await scene.client.post(
            scene.url(), json={"tool_id": scene.tool.id, "enabled_operations": ["search"]}
        )
    ).json()
    second = await scene.app.login(scene.user)
    url, headers = scene.url(f"/{out['id']}"), {"If-Match": out["etag"]}

    async def gate(session: AsyncSession) -> None:
        await SqlBindingStore(session).lock_agent_bindings(scene.agent_id)

    in_flight, responses = await race_behind(
        gate,
        scene.factory,
        pg_engine,
        [
            scene.client.patch(url, json={"require_confirmation": True}, headers=headers),
            second.patch(url, json={"rate_limit_per_minute": 30}, headers=headers),
        ],
    )
    assert in_flight == 2
    assert sorted(response.status_code for response in responses) == [
        HTTPStatus.OK,
        HTTPStatus.PRECONDITION_FAILED,
    ]
    async with scene.factory() as session:
        row = await session.get(ToolBindingTable, out["id"])
    assert row is not None
    assert row.version == 2


async def test_concurrent_creates_respect_the_limit(scene: Scene, pg_engine: AsyncEngine) -> None:
    async with scene.factory() as session:
        tool = await session.get(InstalledToolTable, scene.tool.id)
        assert tool is not None
        session.add_all(
            [make_binding(tool, scene.agent_id, f"b{i}") for i in range(BINDINGS_PER_AGENT_MAX - 1)]
        )
        await session.commit()
    second = await scene.app.login(scene.user)

    async def gate(session: AsyncSession) -> None:
        await SqlBindingStore(session).lock_agent_bindings(scene.agent_id)

    bodies = [
        {"tool_id": scene.tool.id, "enabled_operations": ["search"], "alias": alias}
        for alias in ("left", "right")
    ]
    in_flight, responses = await race_behind(
        gate,
        scene.factory,
        pg_engine,
        [scene.client.post(scene.url(), json=bodies[0]), second.post(scene.url(), json=bodies[1])],
    )
    assert in_flight == 2
    assert sorted(response.status_code for response in responses) == [
        HTTPStatus.CREATED,
        HTTPStatus.CONFLICT,
    ]
    assert await _count(scene.factory, ToolBindingTable, agent_id=scene.agent_id) == (
        BINDINGS_PER_AGENT_MAX
    )


async def test_idempotent_create_writes_once(scene: Scene) -> None:
    headers = {"Idempotency-Key": "pg-once"}
    body = {"tool_id": scene.tool.id, "enabled_operations": ["search"]}
    first = await scene.client.post(scene.url(), json=body, headers=headers)
    again = await scene.client.post(scene.url(), json=body, headers=headers)
    assert first.status_code == again.status_code == HTTPStatus.CREATED
    assert first.json() == again.json()
    assert await _count(scene.factory, ToolBindingTable, agent_id=scene.agent_id) == 1


async def test_credentials_on_postgres(scene: Scene) -> None:
    url = f"{API}/agents/{scene.agent_id}/http-credentials"
    body = {
        "name": "订单系统",
        "kind": "bearer",
        "allowed_origin": "https://api.example.com",
        "secret": {"token": TOKEN},
    }
    out = (await scene.client.post(url, json=body)).json()
    other = (await scene.client.post(url, json=body | {"name": "另一个"})).json()
    async with scene.factory() as session:
        row = await session.get(HttpCredentialTable, out["id"])
    assert row is not None
    assert decrypt_secret(CIPHER, SecretColumn.HTTP_CREDENTIAL, row.id, row.secret_enc) == TOKEN
    renamed = await scene.client.patch(
        f"{url}/{other['id']}", json={"name": "订单系统"}, headers={"If-Match": other["etag"]}
    )
    assert renamed.status_code == HTTPStatus.CONFLICT
    assert renamed.json()["code"] == "HTTP_CREDENTIAL_NAME_DUPLICATE"
    deleted = await scene.client.delete(f"{url}/{out['id']}")
    assert deleted.status_code == HTTPStatus.NO_CONTENT


async def test_egress_rules_on_postgres(scene: Scene) -> None:
    admin = await create_user(scene.factory, "admin", permissions=["tool.read", "tool.manage"])
    client = await scene.app.login(admin)
    url = f"{API}/egress-rules"
    first = await client.post(url, json={"host": "api.example.com", "path_prefix": "/v1"})
    assert first.status_code == HTTPStatus.CREATED, first.text
    other = (await client.post(url, json={"host": "other.example.com"})).json()
    duplicate = await client.patch(
        f"{url}/{other['id']}",
        json={"host": "API.example.com", "path_prefix": "/v1"},
        headers={"If-Match": other["etag"]},
    )
    assert duplicate.status_code == HTTPStatus.CONFLICT
    assert duplicate.json()["code"] == "EGRESS_RULE_DUPLICATE"
    assert [item["host"] for item in (await client.get(url)).json()] == [
        "api.example.com",
        "other.example.com",
    ]


async def test_approve_on_postgres(scene: Scene) -> None:
    admin = await create_user(scene.factory, "reviewer", permissions=["tool.read", "tool.manage"])
    client = await scene.app.login(admin)
    async with scene.factory() as session:
        stmt = select(ToolOperationTable).where(
            ToolOperationTable.tool_id == scene.tool.id, ToolOperationTable.name == "create"
        )
        pending = (await session.execute(stmt)).scalar_one()
    url = f"{API}/tools/{scene.tool.id}/operations/create/approve"
    stale = await client.post(
        url, json={"definition_hash": "f" * 64, "side_effect": True, "enabled": True}
    )
    assert stale.status_code == HTTPStatus.CONFLICT
    body = {"definition_hash": pending.current_hash, "side_effect": True, "enabled": True}
    approved = await client.post(url, json=body)
    assert approved.status_code == HTTPStatus.OK, approved.text
    async with scene.factory() as session:
        row = (await session.execute(stmt)).scalar_one()
        audits = (
            await session.execute(
                select(AuditLogTable.action, AuditLogTable.outcome).where(
                    AuditLogTable.resource_id == scene.tool.id
                )
            )
        ).all()
    assert (row.review_status, row.approved_hash, row.approved_by) == (
        ReviewStatus.APPROVED,
        row.current_hash,
        admin.id,
    )
    assert sorted(audits) == [
        ("toolhub.operation.approve", "failure"),
        ("toolhub.operation.approve", "success"),
    ]
