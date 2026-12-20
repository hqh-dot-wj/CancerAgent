"""资源授权在真实 PostgreSQL 上：写入、覆盖、删除；转移三步同一事务；部门授权经闭包表向下继承。

应用按生产方式装配：请求级事务（open_request_session）、SqlAlchemyIamStore、SqlAuditSink、
资源注册表（探针资源表上的 SQL 解析器）、真实会话 Cookie（RedisSessionStore + FakeAsyncRedis）。
请求结束后在新会话里读库，读到的就是已提交的结果。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Column, MetaData, String, Table, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.audit import AuditEvent, AuditLogTable
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.iam.api.grants import router
from app.iam.deps import DbSessionDep, get_audit_sink
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord, GroupRecord, NewGroup, NewUser, UserRecord
from app.iam.principal import Principal, StorePrincipalLoader
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRef, ResourceRegistry
from app.iam.sessions import RedisSessionStore
from app.iam.tables import ResourceGrantTable
from app.iam.visibility import visible_condition
from tests.conftest import FakeAsyncRedis

pytestmark = pytest.mark.integration

KB = ResourceType.KNOWLEDGE_BASE
KB_ID = "kb_1"
BASE_URL = "/api/admin/v1/iam/resources/knowledge_base/kb_1"
GRANTS_URL = f"{BASE_URL}/grants"
TRANSFER_URL = f"{BASE_URL}/transfer"
SEEDED_AT = datetime(2026, 12, 1, tzinfo=UTC)

# 知识库模块的替身表：不进 Base.metadata，每个用例自己建、自己删（请求各用各的连接，不能用临时表）
_md = MetaData()
KB_TABLE = Table(
    "iam_grants_kb_probe",
    _md,
    Column("id", String(64), primary_key=True),
    Column("owner_id", String(64), nullable=False),
    Column("name", String(128), nullable=False),
)


class ProbeResolver:
    """资源模块的最小 SQL 实现：只读写自己的表，与 IAM 存储共用请求会话。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_resource(self, resource_id: str) -> ResourceRef | None:
        stmt = select(KB_TABLE).where(KB_TABLE.c.id == resource_id)
        row = (await self._session.execute(stmt)).mappings().first()
        if row is None:
            return None
        return ResourceRef(KB, row["id"], owner_id=row["owner_id"], name=row["name"])

    async def transfer_owner(self, resource_id: str, new_owner_id: str) -> None:
        stmt = update(KB_TABLE).where(KB_TABLE.c.id == resource_id).values(owner_id=new_owner_id)
        await self._session.execute(stmt)

    async def count_owned(self, owner_id: str) -> int:
        rows = await self._session.execute(
            select(KB_TABLE.c.id).where(KB_TABLE.c.owner_id == owner_id)
        )
        return len(rows.all())

    async def transfer_all_owned(self, owner_id: str, new_owner_id: str) -> list[str]:
        stmt = (
            update(KB_TABLE)
            .where(KB_TABLE.c.owner_id == owner_id)
            .values(owner_id=new_owner_id)
            .returning(KB_TABLE.c.id)
        )
        return list((await self._session.execute(stmt)).scalars())


@dataclass
class PgGrantsApp:
    app: FastAPI
    factory: async_sessionmaker[AsyncSession]
    sessions: RedisSessionStore
    cookie_name: str
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    async def login(self, user: UserRecord) -> httpx.AsyncClient:
        token, _ = await self.sessions.create_session(user.id, ip=None, user_agent=None)
        # 接线或依赖里的异常要以 500 响应出现（请求事务照常回滚），而不是在测试里直接抛出
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        client = httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers={"X-Requested-With": "fetch"},
        )
        client.cookies.set(self.cookie_name, token)
        self.clients.append(client)
        return client


@pytest.fixture
async def kb_table(pg_engine: AsyncEngine) -> AsyncIterator[None]:
    async with pg_engine.begin() as conn:
        await conn.run_sync(_md.drop_all)
        await conn.run_sync(_md.create_all)
    try:
        yield
    finally:
        async with pg_engine.begin() as conn:
            await conn.run_sync(_md.drop_all)


@pytest.fixture
async def pg_app(
    kb_table: None,
    pg_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> AsyncIterator[PgGrantsApp]:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    registry = ResourceRegistry()
    registry.register(KB, ProbeResolver)
    sessions = RedisSessionStore.from_settings(FakeAsyncRedis(), test_settings)
    app.state.settings = test_settings
    app.state.db = SimpleNamespace(session_factory=pg_session_factory)
    app.state.iam_store_factory = SqlAlchemyIamStore
    app.state.iam_sessions = sessions
    app.state.iam_resources = registry
    harness = PgGrantsApp(
        app=app,
        factory=pg_session_factory,
        sessions=sessions,
        cookie_name=test_settings.resolved_session_cookie_name(),
    )
    try:
        yield harness
    finally:
        await asyncio.gather(*(client.aclose() for client in harness.clients))


# ---------------------------------------------------------------- 造数与读库


@asynccontextmanager
async def committed(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[tuple[SqlAlchemyIamStore, AsyncSession]]:
    async with factory() as session:
        yield SqlAlchemyIamStore(session), session
        await session.commit()


async def new_user(store: SqlAlchemyIamStore, username: str) -> UserRecord:
    """已改过初始密码的账号：NewUser 默认要求改密，那样除 /me 外的接口都会 403。"""
    return await store.create_user(
        NewUser(
            username=username,
            display_name=username,
            password_hash="!unusable",
            must_change_password=False,
        )
    )


async def new_group(
    store: SqlAlchemyIamStore, name: str, parent: GroupRecord | None = None
) -> GroupRecord:
    return await store.create_group(NewGroup(name=name, parent_id=parent.id if parent else None))


async def add_kb(session: AsyncSession, owner: UserRecord) -> None:
    await session.execute(insert(KB_TABLE).values(id=KB_ID, owner_id=owner.id, name="手册"))


async def put_grant(store: SqlAlchemyIamStore, subject: Subject, level: Level) -> None:
    await store.upsert_resource_grant(
        GrantRecord(KB, KB_ID, subject, level, granted_by=None, granted_at=SEEDED_AT)
    )


def user_of(user: UserRecord) -> Subject:
    return Subject(SubjectType.USER, user.id)


def body(subject_type: str, subject_id: str, level: int) -> dict[str, object]:
    return {"subject_type": subject_type, "subject_id": subject_id, "level": level}


async def kb_owner(session: AsyncSession) -> str:
    stmt = select(KB_TABLE.c.owner_id).where(KB_TABLE.c.id == KB_ID)
    return str((await session.execute(stmt)).scalar_one())


async def grant_rows(session: AsyncSession) -> dict[tuple[str, str], tuple[int, str | None]]:
    grant = ResourceGrantTable
    stmt = select(grant.subject_type, grant.subject_id, grant.level, grant.granted_by).where(
        grant.resource_type == KB.value, grant.resource_id == KB_ID
    )
    rows = (await session.execute(stmt)).all()
    return {(stype, sid): (level, by) for stype, sid, level, by in rows}


async def audit_entries(factory: async_sessionmaker[AsyncSession]) -> list[AuditLogTable]:
    async with factory() as session:
        stmt = select(AuditLogTable).order_by(AuditLogTable.at, AuditLogTable.action)
        return list((await session.execute(stmt)).scalars())


async def committed_state(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[str, dict[tuple[str, str], tuple[int, str | None]]]:
    async with factory() as session:
        return await kb_owner(session), await grant_rows(session)


# ---------------------------------------------------------------- 写入、覆盖、删除


async def test_grant_is_written_overwritten_and_deleted(pg_app: PgGrantsApp) -> None:
    async with committed(pg_app.factory) as (store, session):
        owner = await new_user(store, "owner")
        bob = await new_user(store, "bob")
        manager = await new_user(store, "manager")
        await add_kb(session, owner)
        await put_grant(store, user_of(manager), Level.MANAGE)
    as_owner = await pg_app.login(owner)

    resp = await as_owner.put(GRANTS_URL, json=body("user", bob.id, 3))
    assert resp.status_code == HTTPStatus.OK
    _, rows = await committed_state(pg_app.factory)
    assert rows[("user", bob.id)] == (3, owner.id)

    resp = await as_owner.put(GRANTS_URL, json=body("user", bob.id, 1))
    assert resp.status_code == HTTPStatus.OK
    _, rows = await committed_state(pg_app.factory)
    assert rows == {("user", bob.id): (1, owner.id), ("user", manager.id): (4, None)}

    # 规则拒绝：请求事务回滚，拒绝审计走独立事务照样落库
    as_manager = await pg_app.login(manager)
    denied = await as_manager.put(GRANTS_URL, json=body("user", bob.id, 4))
    assert denied.json()["code"] == "LEVEL_NOT_GRANTABLE"

    resp = await as_owner.delete(f"{GRANTS_URL}/user/{bob.id}")
    assert resp.status_code == HTTPStatus.NO_CONTENT
    _, rows = await committed_state(pg_app.factory)
    assert rows == {("user", manager.id): (4, None)}

    entries = await audit_entries(pg_app.factory)
    assert [(e.action, e.outcome, e.error_code) for e in entries] == [
        ("iam.grant.set", "success", None),
        ("iam.grant.set", "success", None),
        ("authz.denied", "denied", "LEVEL_NOT_GRANTABLE"),
        ("iam.grant.remove", "success", None),
    ]
    assert {(e.resource_type, e.resource_id, e.resource_name) for e in entries} == {
        ("knowledge_base", KB_ID, "手册")
    }
    assert entries[1].summary["previous_level"] == Level.EDIT
    assert entries[2].actor_id == manager.id


# ---------------------------------------------------------------- 转移：三步同一事务


async def test_transfer_commits_all_three_steps(pg_app: PgGrantsApp) -> None:
    async with committed(pg_app.factory) as (store, session):
        owner = await new_user(store, "owner")
        heir = await new_user(store, "heir")
        await add_kb(session, owner)
        await put_grant(store, user_of(heir), Level.EDIT)
    client = await pg_app.login(owner)

    resp = await client.post(TRANSFER_URL, json={"new_owner_id": heir.id})
    assert resp.status_code == HTTPStatus.NO_CONTENT
    assert await committed_state(pg_app.factory) == (heir.id, {("user", owner.id): (4, owner.id)})
    (entry,) = await audit_entries(pg_app.factory)
    assert entry.action == "iam.resource.transfer"
    assert entry.summary == {"old_owner_id": owner.id, "new_owner_id": heir.id}


@dataclass
class FailingAuditSink:
    """同事务的 record 一律失败：此时转移的三步都已执行，先在本事务里读一遍再抛错。"""

    session: AsyncSession
    seen: list[tuple[str, dict[tuple[str, str], tuple[int, str | None]]]] = field(
        default_factory=list
    )

    async def record(self, event: AuditEvent) -> None:
        self.seen.append((await kb_owner(self.session), await grant_rows(self.session)))
        raise RuntimeError(f"审计写入失败: {event.action}")

    async def record_detached(self, event: AuditEvent) -> None:
        return None

    async def record_denied(self, event: AuditEvent, *, throttle_key: str) -> None:
        return None


async def test_transfer_rolls_back_all_three_steps_together(pg_app: PgGrantsApp) -> None:
    async with committed(pg_app.factory) as (store, session):
        owner = await new_user(store, "owner")
        heir = await new_user(store, "heir")
        await add_kb(session, owner)
        await put_grant(store, user_of(heir), Level.EDIT)
    sinks: list[FailingAuditSink] = []

    async def failing_sink(session: DbSessionDep) -> FailingAuditSink:
        sink = FailingAuditSink(session)
        sinks.append(sink)
        return sink

    pg_app.app.dependency_overrides[get_audit_sink] = failing_sink
    client = await pg_app.login(owner)
    resp = await client.post(TRANSFER_URL, json={"new_owner_id": heir.id})
    assert resp.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    # 出错前三步都在这个事务里：所有者已改、原所有者有「管理」行、新所有者的行已删
    (sink,) = sinks
    assert sink.seen == [(heir.id, {("user", owner.id): (4, owner.id)})]
    # 回滚后一步也没留下
    before = (owner.id, {("user", heir.id): (3, None)})
    assert await committed_state(pg_app.factory) == before
    assert await audit_entries(pg_app.factory) == []


# ---------------------------------------------------------------- 部门授权向下继承


async def test_department_grant_reaches_members_of_sub_departments(pg_app: PgGrantsApp) -> None:
    async with committed(pg_app.factory) as (store, session):
        owner = await new_user(store, "owner")
        member = await new_user(store, "member")
        outsider = await new_user(store, "outsider")
        center = await new_group(store, "研发中心")
        platform = await new_group(store, "平台部", center)
        infra = await new_group(store, "基础组", platform)
        await store.set_user_groups(member.id, [infra.id])
        await add_kb(session, owner)
    as_owner = await pg_app.login(owner)
    resp = await as_owner.put(GRANTS_URL, json=body("group", center.id, 4))
    assert resp.status_code == HTTPStatus.OK
    assert resp.json()["subject"]["detail"] is None

    as_member = await pg_app.login(member)
    listing = await as_member.get(GRANTS_URL)
    assert listing.status_code == HTTPStatus.OK
    assert listing.json()["grantable_levels"] == [1, 2, 3]
    as_outsider = await pg_app.login(outsider)
    assert (await as_outsider.get(GRANTS_URL)).status_code == HTTPStatus.NOT_FOUND

    async with pg_app.factory() as session:
        store = SqlAlchemyIamStore(session)
        member_p = await _principal(store, member)
        outsider_p = await _principal(store, outsider)
        assert center.id in member_p.group_ids
        levels = await store.list_max_grant_levels(KB, [KB_ID], member_p.subjects())
        assert levels == {KB_ID: Level.MANAGE}
        assert await store.list_max_grant_levels(KB, [KB_ID], outsider_p.subjects()) == {}
        assert await _visible(session, member_p, "grant") == {KB_ID}
        assert await _visible(session, outsider_p, None) == set()


async def _principal(store: SqlAlchemyIamStore, user: UserRecord) -> Principal:
    principal = await StorePrincipalLoader(store).load_principal(user.id)
    assert principal is not None
    return principal


async def _visible(session: AsyncSession, principal: Principal, action: str | None) -> set[str]:
    condition = visible_condition(
        principal, KB, id_column=KB_TABLE.c.id, owner_column=KB_TABLE.c.owner_id, action=action
    )
    rows = await session.execute(select(KB_TABLE.c.id).where(condition))
    return set(rows.scalars())
