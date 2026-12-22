"""agent 模块给 runtime 的门面（PG，docs/design/agent-v1.md 第 10.1、13.4、17 节）。

- get_agent_brief：已删除、不存在、id 不合法都是 None；
- load_published_snapshot：默认取当前版本，也能按版本取；三种错误各报各的；
- compile_debug_snapshot：按调试人的权限、用发布的编译函数编草稿，不写 agent_version；
  revision 过期 412，图有问题 400 GRAPH_INVALID；
- check_snapshot_resources：按快照的资源清单复查存在、状态和使用权。
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import service
from app.agent.dsl import SnapshotLimits, SnapshotResources
from app.agent.enums import AgentKind, AgentStatus
from app.agent.resources import register_agent_resources
from app.agent.service import AccessScope
from app.agent.tables import AgentTable, AgentVersionTable
from app.agent.validation import IssueCode
from app.core.config import Settings
from app.core.errors import AppError
from app.iam.permissions import Level, ResourceType
from app.iam.ports import UserRecord
from app.iam.principal import Principal
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRegistry
from app.knowledge.resources import register_knowledge_resources
from tests.helpers.agent_app import (
    CHAT_MODEL,
    FakeTargets,
    grant,
    graph_with_model,
    install_fake_targets,
    user_subject,
)
from tests.helpers.agent_seed import make_snapshot, seed_agent, seed_version
from tests.helpers.knowledge_app import create_user

pytestmark = pytest.mark.integration


@pytest.fixture
def targets(monkeypatch: pytest.MonkeyPatch) -> FakeTargets:
    fake = install_fake_targets(monkeypatch)
    fake.add(CHAT_MODEL)
    return fake


@pytest.fixture
def settings(test_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """compile_debug_snapshot 的签名里没有 settings，平台默认上限取 get_settings()。"""
    monkeypatch.setattr(service, "get_settings", lambda: test_settings)
    return test_settings


def _principal(user: UserRecord) -> Principal:
    return Principal(
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        permissions=frozenset(),
    )


def _scope(session: AsyncSession, user: UserRecord) -> AccessScope:
    registry = ResourceRegistry()
    register_agent_resources(registry)
    register_knowledge_resources(registry)
    return AccessScope(
        principal=_principal(user),
        grants=SqlAlchemyIamStore(session),
        resources=registry.bind(session),
    )


async def _seed(
    factory: async_sessionmaker[AsyncSession], owner: UserRecord, *, versions: int = 0, **kw: Any
) -> tuple[AgentTable, list[AgentVersionTable]]:
    async with factory() as session:
        row = await seed_agent(session, owner_id=owner.id, **kw)
        made = [await seed_version(session, row, version=n + 1) for n in range(versions)]
        await session.commit()
    return row, made


async def _error(call: Any) -> AppError:
    with pytest.raises(AppError) as caught:
        await call
    return caught.value


async def test_agent_brief(pg_session_factory: async_sessionmaker[AsyncSession]) -> None:
    owner = await create_user(pg_session_factory, "owner")
    row, (version,) = await _seed(pg_session_factory, owner, versions=1, kind=AgentKind.TASK)
    deleted, _ = await _seed(pg_session_factory, owner, status=AgentStatus.DELETED)
    async with pg_session_factory() as session:
        brief = await service.get_agent_brief(session, str(row.id))
        assert brief == service.AgentBrief(
            id=str(row.id),
            name=row.name,
            kind=AgentKind.TASK,
            owner_id=owner.id,
            current_version_id=str(version.id),
        )
        for missing in (str(deleted.id), str(uuid.uuid4()), "not-a-uuid"):
            assert await service.get_agent_brief(session, missing) is None


async def test_load_published_snapshot(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    owner = await create_user(pg_session_factory, "owner")
    row, (v1, v2) = await _seed(pg_session_factory, owner, versions=2, graph=graph_with_model())
    never, _ = await _seed(pg_session_factory, owner)
    other, (foreign,) = await _seed(pg_session_factory, owner, versions=1)
    async with pg_session_factory() as session:
        current = await service.load_published_snapshot(session, str(row.id))
        assert (current.agent_version_id, current.version) == (str(v2.id), 2)
        assert current.snapshot.graph == graph_with_model()
        older = await service.load_published_snapshot(session, str(row.id), version_id=str(v1.id))
        assert older.version == 1
        cases = {
            "AGENT_NOT_FOUND": service.load_published_snapshot(session, "not-a-uuid"),
            "AGENT_NOT_PUBLISHED": service.load_published_snapshot(session, str(never.id)),
            "AGENT_VERSION_NOT_FOUND": service.load_published_snapshot(
                session, str(row.id), version_id=str(foreign.id)
            ),
        }
        for code, call in cases.items():
            assert (await _error(call)).code == code


async def test_compile_debug_snapshot(
    pg_session_factory: async_sessionmaker[AsyncSession], targets: FakeTargets, settings: Settings
) -> None:
    owner = await create_user(pg_session_factory, "owner")
    debugger = await create_user(pg_session_factory, "debugger")
    row, _ = await _seed(pg_session_factory, owner, graph=graph_with_model())
    blank, _ = await _seed(pg_session_factory, owner)
    agent_id = str(row.id)
    async with pg_session_factory() as session:
        scope = _scope(session, debugger)
        stale = await _error(
            service.compile_debug_snapshot(session, scope, agent_id=agent_id, draft_revision=2)
        )
        assert (stale.status_code, stale.code) == (412, "ETAG_MISMATCH")
        unusable = await _error(
            service.compile_debug_snapshot(session, scope, agent_id=agent_id, draft_revision=1)
        )
        assert [item["code"] for item in unusable.extensions["issues"]] == ["MODEL_NOT_USABLE"]
        invalid = await _error(
            service.compile_debug_snapshot(session, scope, agent_id=str(blank.id), draft_revision=1)
        )
        assert invalid.code == "GRAPH_INVALID"
        gone = service.compile_debug_snapshot(
            session, scope, agent_id=str(uuid.uuid4()), draft_revision=1
        )
        assert (await _error(gone)).code == "AGENT_NOT_FOUND"

    await grant(
        pg_session_factory, ResourceType.MODEL, CHAT_MODEL, user_subject(debugger), Level.USE
    )
    async with pg_session_factory() as session:
        scope = _scope(session, debugger)
        compiled = await service.compile_debug_snapshot(
            session, scope, agent_id=agent_id, draft_revision=1
        )
        count = (
            await session.execute(select(func.count()).select_from(AgentVersionTable))
        ).scalar_one()
    assert (compiled.agent_id, compiled.agent_version_id, compiled.version) == (
        agent_id,
        None,
        None,
    )
    assert compiled.snapshot.published_by == debugger.id
    assert compiled.snapshot.graph == graph_with_model()
    assert compiled.snapshot.resources == SnapshotResources(models=[CHAT_MODEL])
    assert compiled.snapshot.limits == SnapshotLimits(
        max_node_executions=settings.runtime_chat_max_node_executions,
        timeout_seconds=settings.runtime_chat_timeout_seconds,
        max_run_tokens=settings.runtime_chat_max_run_tokens,
    )
    assert count == 0


async def test_check_snapshot_resources(
    pg_session_factory: async_sessionmaker[AsyncSession], targets: FakeTargets
) -> None:
    publisher = await create_user(pg_session_factory, "publisher")
    stranger = await create_user(pg_session_factory, "stranger")
    await grant(
        pg_session_factory, ResourceType.MODEL, CHAT_MODEL, user_subject(publisher), Level.USE
    )
    resources = SnapshotResources(models=[CHAT_MODEL])
    snapshot = make_snapshot(graph_with_model(), published_by=publisher.id, resources=resources)
    async with pg_session_factory() as session:
        assert (
            await service.check_snapshot_resources(session, _scope(session, publisher), snapshot)
            == []
        )
        denied = await service.check_snapshot_resources(
            session, _scope(session, stranger), snapshot
        )
        assert [issue.code for issue in denied] == [IssueCode.MODEL_NOT_USABLE]
        targets.add(CHAT_MODEL, enabled=False)
        missing_kb = snapshot.model_copy(
            update={
                "resources": SnapshotResources(
                    models=[CHAT_MODEL], knowledge_bases=[str(uuid.uuid4())]
                )
            }
        )
        issues = await service.check_snapshot_resources(
            session, _scope(session, publisher), missing_kb
        )
    assert [(issue.code, issue.node_id) for issue in issues] == [
        (IssueCode.MODEL_DISABLED, None),
        (IssueCode.KB_NOT_FOUND, None),
    ]
