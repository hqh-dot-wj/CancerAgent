"""谁能看运行、运行时复查（docs/design/agent-v1.md 第 8、13.4 节），PostgreSQL。

运行接口：发起人，或对智能体有 logs（管理级、所有者）；别人一律 404 RUN_NOT_FOUND，
不区分不存在和无权，也不记拒绝审计。复查用 A2 真实的 check_snapshot_resources 和知识库解析器。

放在 integration 下是因为要连 PostgreSQL（Windows 上的 Selector 事件循环只在这里的 conftest 配了），
同时打 security 标记。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from http import HTTPStatus

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dsl import SnapshotResources, default_graph
from app.agent.enums import AgentKind
from app.agent.tables import AgentTable
from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.iam.permissions import Level, ResourceType
from app.iam.ports import UserRecord, UserStatus
from app.iam.repo import SqlAlchemyIamStore
from app.knowledge.enums import KnowledgeBaseStatus
from app.runtime.access import make_access_check
from app.runtime.enums import RunErrorCode, RunStatus
from app.runtime.router import RUNTIME_API_PREFIX
from app.runtime.tables import RunTable
from tests.helpers.agent_app import grant, revoke, user_subject
from tests.helpers.agent_seed import make_snapshot, seed_agent, seed_run
from tests.helpers.knowledge_app import create_user
from tests.helpers.knowledge_seed import seed_kb
from tests.helpers.runtime_app import RuntimeTestApp, build_runtime_app, grant_agent

pytestmark = [pytest.mark.integration, pytest.mark.security]

# 快照里没有工具和 HTTP 请求，agent_id 只是按 AccessCheck 的签名传
NO_TOOLS_AGENT_ID = "00000000-0000-0000-0000-000000000001"

RUN_READS = ("", "/events", "/steps", f"/steps/{uuid.uuid4()}", "/variables")


@pytest.fixture
async def rapp(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> AsyncIterator[RuntimeTestApp]:
    harness = build_runtime_app(pg_session_factory, settings=test_settings)
    try:
        yield harness
    finally:
        await harness.aclose()


def _run_url(run_id: object, suffix: str = "") -> str:
    return f"{RUNTIME_API_PREFIX}/runs/{run_id}{suffix}"


async def _seed(rapp: RuntimeTestApp) -> tuple[UserRecord, UserRecord, AgentTable, RunTable]:
    """所有者的智能体上，builder 发起的一次（已结束的）调试运行。"""
    owner = await create_user(rapp.factory, "owner")
    builder = await create_user(rapp.factory, "builder")
    async with rapp.factory() as session:
        agent = await seed_agent(session, owner_id=owner.id)
        run = await seed_run(session, agent, created_by=builder.id, status=RunStatus.SUCCEEDED)
        await session.commit()
    return owner, builder, agent, run


async def _assert_hidden(client: httpx.AsyncClient, run_id: object) -> None:
    for suffix in RUN_READS:
        response = await client.get(_run_url(run_id, suffix))
        assert response.status_code == HTTPStatus.NOT_FOUND, suffix
        assert response.json()["code"] == "RUN_NOT_FOUND", suffix
    cancel = await client.post(_run_url(run_id, "/cancel"))
    assert cancel.status_code == HTTPStatus.NOT_FOUND
    assert cancel.json()["code"] == "RUN_NOT_FOUND"


async def test_other_peoples_runs_are_always_404(rapp: RuntimeTestApp) -> None:
    _, builder, agent, run = await _seed(rapp)
    stranger = await create_user(rapp.factory, "stranger")
    editor = await create_user(rapp.factory, "editor")
    # 编辑级没有 logs：能调试自己的，看不了别人的运行
    await grant_agent(rapp.factory, agent.id, editor, Level.EDIT)
    for user in (stranger, editor):
        await _assert_hidden(await rapp.login(user), run.id)
    creator = await rapp.login(builder)
    for run_id in (uuid.uuid4(), "not-a-uuid"):
        await _assert_hidden(creator, run_id)
    async with rapp.factory() as session:
        denied = (
            await session.execute(
                select(AuditLogTable).where(AuditLogTable.action == "authz.denied")
            )
        ).all()
    assert denied == []


async def test_creator_and_logs_holders_can_see_the_run(rapp: RuntimeTestApp) -> None:
    owner, builder, agent, run = await _seed(rapp)
    manager = await create_user(rapp.factory, "manager")
    await grant_agent(rapp.factory, agent.id, manager, Level.MANAGE)
    # 发起人后来没有任何授权了，照样能看自己发起的运行
    for user in (builder, owner, manager):
        client = await rapp.login(user)
        detail = await client.get(_run_url(run.id))
        assert detail.status_code == HTTPStatus.OK, user.username
        assert detail.json()["created_by"] == builder.id
        steps = await client.get(_run_url(run.id, "/steps"))
        assert (steps.status_code, steps.json()) == (HTTPStatus.OK, [])
        # 种子运行没有存变量池：各组为空
        variables = await client.get(_run_url(run.id, "/variables"))
        assert variables.status_code == HTTPStatus.OK
        assert variables.json() == {"sys": [], "conv": [], "nodes": {}}
        events = await client.get(_run_url(run.id, "/events"))
        assert "event: run.end" in events.text
        cancel = await client.post(_run_url(run.id, "/cancel"))
        assert cancel.status_code == HTTPStatus.ACCEPTED


async def test_logs_holder_can_cancel_someone_elses_run(rapp: RuntimeTestApp) -> None:
    owner = await create_user(rapp.factory, "owner")
    builder = await create_user(rapp.factory, "builder")
    async with rapp.factory() as session:
        agent = await seed_agent(session, owner_id=owner.id)
        queued = await seed_run(session, agent, created_by=builder.id)
        await session.commit()
    response = await (await rapp.login(owner)).post(_run_url(queued.id, "/cancel"))
    assert response.status_code == HTTPStatus.ACCEPTED
    async with rapp.factory() as session:
        status = (
            await session.execute(select(RunTable.status).where(RunTable.id == queued.id))
        ).scalar_one()
    assert status == RunStatus.CANCELLED.value


async def test_runtime_recheck_follows_the_publishers_kb_use(rapp: RuntimeTestApp) -> None:
    kb_owner = await create_user(rapp.factory, "kb_owner")
    publisher = await create_user(rapp.factory, "publisher")
    async with rapp.factory() as session:
        kb = await seed_kb(session, owner_id=kb_owner.id, name="产品手册")
        await session.commit()
    kb_id = str(kb.id)
    await grant(
        rapp.factory, ResourceType.KNOWLEDGE_BASE, kb_id, user_subject(publisher), Level.USE
    )
    snapshot = make_snapshot(
        default_graph(AgentKind.CHAT),
        published_by=publisher.id,
        resources=SnapshotResources(knowledge_bases=[kb_id]),
    )
    check = make_access_check(rapp.app.state.iam_resources)

    async def recheck() -> object:
        async with rapp.factory() as session:
            return await check(session, snapshot)

    assert await recheck() is None
    await revoke(rapp.factory, ResourceType.KNOWLEDGE_BASE, kb_id)
    lost = await recheck()
    assert lost is not None
    assert lost.code == RunErrorCode.REPUBLISH_REQUIRED
    assert kb_id in lost.message

    await grant(
        rapp.factory, ResourceType.KNOWLEDGE_BASE, kb_id, user_subject(publisher), Level.USE
    )
    assert await recheck() is None
    async with rapp.factory() as session:
        await SqlAlchemyIamStore(session).update_user(publisher.id, {"status": UserStatus.DISABLED})
        await session.commit()
    disabled = await recheck()
    assert disabled is not None
    assert disabled.code == RunErrorCode.REPUBLISH_REQUIRED


async def test_runtime_recheck_reports_deleted_kb(rapp: RuntimeTestApp) -> None:
    publisher = await create_user(rapp.factory, "publisher")
    async with rapp.factory() as session:
        kb = await seed_kb(
            session, owner_id=publisher.id, status=KnowledgeBaseStatus.DELETING.value
        )
        await session.commit()
    snapshot = make_snapshot(
        default_graph(AgentKind.CHAT),
        published_by=publisher.id,
        resources=SnapshotResources(knowledge_bases=[str(kb.id)]),
    )
    async with rapp.factory() as session:
        check = make_access_check(rapp.app.state.iam_resources)
        error = await check(session, snapshot, NO_TOOLS_AGENT_ID)
    assert error is not None
    assert error.code == RunErrorCode.REPUBLISH_REQUIRED
