"""角色接口跑在真实 PostgreSQL 上：请求级事务、SqlAlchemyIamStore 与审计表一起验证。

- 角色增删改，权限码整体替换（role_permission 的行与请求完全一致）；
- PUT /users/{id}/roles：一条 INSERT、一条 DELETE 完成批量绑定与撤销，审计随业务同事务提交；
- 有角色违规时整个请求不生效，拒绝审计走独立事务照样落库；
- 数据库 CHECK 拒绝把超级管理员绑给部门（接口在写库之前就拒绝）；删除角色时绑定一起删除；
- 两个超级管理员同时撤销对方：咨询锁让后拿到锁的请求重新计数，始终保留一个。

应用按生产方式装配：app.state.db 提供请求级事务，get_iam_store 用 SqlAlchemyIamStore，
get_audit_sink 用 SqlAuditSink；只有会话存储用 FakeAsyncRedis。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.core.redis import TokenBucketLimiter
from app.iam.api.roles import router
from app.iam.permissions import SUPER_ADMIN_ROLE_ID, SubjectType
from app.iam.ports import GroupRecord, NewGroup, NewRole, NewUser, RoleRecord, UserRecord
from app.iam.repo import SqlAlchemyIamStore, ensure_default_roles
from app.iam.sessions import RedisSessionStore
from app.iam.tables import RoleBindingTable, RolePermissionTable, RoleTable
from tests.conftest import FakeAsyncRedis
from tests.helpers.iam_app import BASE_URL, CSRF_HEADERS, RedisManagerStub
from tests.helpers.iam_roles_support import (
    ASSIGN,
    BUILDER_CODES,
    ROLES_URL,
    binding,
    binding_url,
    bindings_url,
    group_of,
    role_url,
    subject_body,
    user_of,
    user_roles_url,
)
from tests.helpers.pg_race import race_behind

pytestmark = pytest.mark.integration

AuditRow = tuple[str, str, str]
RENDEZVOUS_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class _Database:
    """生产里 app.state.db 是 DatabaseManager；请求级事务与审计独立事务只用到 session_factory。"""

    session_factory: async_sessionmaker[AsyncSession]


@dataclass
class PgRolesApp:
    app: FastAPI
    factory: async_sessionmaker[AsyncSession]
    sessions: RedisSessionStore
    cookie_name: str
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    async def seed_user(self, username: str, *, role_ids: Collection[str] = ()) -> UserRecord:
        async with self.factory() as session:
            store = SqlAlchemyIamStore(session)
            data = NewUser(
                username=username,
                display_name=username,
                password_hash="argon2-hash",
                must_change_password=False,
            )
            user = await store.create_user(data)
            await store.add_role_bindings([binding(rid, user_of(user.id)) for rid in role_ids])
            await session.commit()
        return user

    async def seed_role(self, name: str, *codes: str) -> RoleRecord:
        async with self.factory() as session:
            data = NewRole(name=name, description="", permissions=frozenset(codes))
            role = await SqlAlchemyIamStore(session).create_role(data)
            await session.commit()
        return role

    async def seed_group(self, name: str) -> GroupRecord:
        async with self.factory() as session:
            group = await SqlAlchemyIamStore(session).create_group(NewGroup(name=name))
            await session.commit()
        return group

    async def login(self, user: UserRecord) -> httpx.AsyncClient:
        token, _ = await self.sessions.create_session(user.id, ip=None, user_agent=None)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url=BASE_URL, headers=CSRF_HEADERS
        )
        client.cookies.set(self.cookie_name, token)
        self.clients.append(client)
        return client

    async def direct_roles(self, user_id: str) -> set[str]:
        async with self.factory() as session:
            roles = await SqlAlchemyIamStore(session).list_user_roles([user_id])
        return {role.id for role in roles[user_id]}

    async def scalar(self, stmt: Any) -> Any:
        async with self.factory() as session:
            return (await session.execute(stmt)).scalar_one()

    async def audit_rows(self) -> list[AuditRow]:
        """(动作, 资源 id, 结果)，排序后比较：同一请求里的几条审计时间可能相同。"""
        stmt = select(AuditLogTable.action, AuditLogTable.resource_id, AuditLogTable.outcome)
        async with self.factory() as session:
            rows = (await session.execute(stmt)).all()
        return sorted((action, rid or "", outcome) for action, rid, outcome in rows)


@pytest.fixture
async def pg_app(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> AsyncIterator[PgRolesApp]:
    async with pg_session_factory() as session:
        await ensure_default_roles(session)
        await session.commit()
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    redis = FakeAsyncRedis()
    sessions = RedisSessionStore.from_settings(redis, test_settings)
    app.state.settings = test_settings
    app.state.db = _Database(pg_session_factory)
    app.state.iam_store_factory = SqlAlchemyIamStore
    app.state.iam_sessions = sessions
    app.state.redis = RedisManagerStub(client=redis, limiter=TokenBucketLimiter(redis))
    harness = PgRolesApp(
        app=app,
        factory=pg_session_factory,
        sessions=sessions,
        cookie_name=test_settings.resolved_session_cookie_name(),
    )
    try:
        yield harness
    finally:
        await asyncio.gather(*(client.aclose() for client in harness.clients))


@contextmanager
def recorded_statements(engine: AsyncEngine) -> Iterator[list[str]]:
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


def permissions_of(role_id: str) -> Any:
    return select(func.array_agg(RolePermissionTable.permission)).where(
        RolePermissionTable.role_id == role_id
    )


def bindings_of(role_id: str, subject_type: SubjectType | None = None) -> Any:
    stmt = select(func.count()).where(RoleBindingTable.role_id == role_id)
    if subject_type is not None:
        stmt = stmt.where(RoleBindingTable.subject_type == subject_type.value)
    return stmt


async def test_role_crud_replaces_permissions_as_a_whole(pg_app: PgRolesApp) -> None:
    root = await pg_app.login(await pg_app.seed_user("root", role_ids=[SUPER_ADMIN_ROLE_ID]))
    body = {"name": "运营", "permissions": ["model.read", "tool.read"]}
    created = await root.post(ROLES_URL, json=body)
    assert created.status_code == HTTPStatus.CREATED
    role_id = created.json()["id"]
    assert set(await pg_app.scalar(permissions_of(role_id))) == {"model.read", "tool.read"}

    patch = {"name": "运营组", "permissions": ["tool.read", "agent.create"]}
    patched = await root.patch(role_url(role_id), json=patch)
    assert patched.status_code == HTTPStatus.OK
    assert patched.json()["permissions"] == ["agent.create", "tool.read"]
    assert set(await pg_app.scalar(permissions_of(role_id))) == {"agent.create", "tool.read"}
    listed = {item["id"]: item for item in (await root.get(ROLES_URL)).json()}
    assert (listed[role_id]["name"], listed[role_id]["permissions"]) == (
        "运营组",
        ["agent.create", "tool.read"],
    )

    taken = await root.patch(role_url(role_id), json={"name": "审计员"})
    assert taken.status_code == HTTPStatus.CONFLICT
    assert taken.json()["code"] == "ROLE_NAME_TAKEN"

    deleted = await root.delete(role_url(role_id))
    assert deleted.status_code == HTTPStatus.NO_CONTENT
    assert await pg_app.scalar(permissions_of(role_id)) is None
    async with pg_app.factory() as session:
        assert await SqlAlchemyIamStore(session).get_role(role_id) is None
    assert await pg_app.audit_rows() == [
        ("iam.role.create", role_id, "success"),
        ("iam.role.delete", role_id, "success"),
        ("iam.role.update", role_id, "success"),
    ]


async def test_set_user_roles_batches_writes_and_audits(
    pg_app: PgRolesApp, pg_engine: AsyncEngine
) -> None:
    root = await pg_app.login(await pg_app.seed_user("root", role_ids=[SUPER_ADMIN_ROLE_ID]))
    ops = await pg_app.seed_role("运营", "model.read")
    duty = await pg_app.seed_role("值班", "tool.read")
    bob = await pg_app.seed_user("bob", role_ids=["role_builder", "role_auditor"])
    body = {"role_ids": ["role_auditor", ops.id, duty.id]}
    with recorded_statements(pg_engine) as statements:
        resp = await root.put(user_roles_url(bob.id), json=body)
    assert resp.status_code == HTTPStatus.OK
    assert [role["id"] for role in resp.json()["roles"]] == ["role_auditor", ops.id, duty.id]
    inserts = [s for s in statements if s.startswith("INSERT INTO role_binding")]
    deletes = [s for s in statements if s.startswith("DELETE FROM role_binding")]
    assert (len(inserts), len(deletes)) == (1, 1)
    assert await pg_app.direct_roles(bob.id) == {"role_auditor", ops.id, duty.id}
    assert await pg_app.audit_rows() == sorted(
        [
            ("iam.role.bind", duty.id, "success"),
            ("iam.role.bind", ops.id, "success"),
            ("iam.role.unbind", "role_builder", "success"),
        ]
    )


async def test_rejected_set_user_roles_keeps_data_and_denial(pg_app: PgRolesApp) -> None:
    assigner_role = await pg_app.seed_role("分配者", ASSIGN, *BUILDER_CODES)
    ops = await pg_app.seed_role("运营", "model.read")
    assigner = await pg_app.login(await pg_app.seed_user("assigner", role_ids=[assigner_role.id]))
    bob = await pg_app.seed_user("bob", role_ids=[ops.id])
    body = {"role_ids": ["role_builder", "role_admin"]}
    resp = await assigner.put(user_roles_url(bob.id), json=body)
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert resp.json()["code"] == "PRIVILEGE_ESCALATION"
    assert await pg_app.direct_roles(bob.id) == {ops.id}
    assert await pg_app.audit_rows() == [("authz.denied", "role_admin", "denied")]


async def test_database_keeps_super_admin_on_users_only(pg_app: PgRolesApp) -> None:
    group = await pg_app.seed_group("研发")
    row = {
        "role_id": SUPER_ADMIN_ROLE_ID,
        "subject_type": SubjectType.GROUP.value,
        "subject_id": group.id,
        "granted_at": datetime.now(tz=UTC),
    }
    async with pg_app.factory() as session:
        with pytest.raises(IntegrityError, match="super_admin_user_only"):
            await session.execute(insert(RoleBindingTable).values(row))
    root = await pg_app.login(await pg_app.seed_user("root", role_ids=[SUPER_ADMIN_ROLE_ID]))
    resp = await root.post(bindings_url(SUPER_ADMIN_ROLE_ID), json=subject_body(group_of(group.id)))
    assert resp.status_code == HTTPStatus.CONFLICT
    assert resp.json()["code"] == "GROUP_BINDING_NOT_ALLOWED"
    assert await pg_app.scalar(bindings_of(SUPER_ADMIN_ROLE_ID, SubjectType.GROUP)) == 0


async def test_delete_role_removes_its_bindings(pg_app: PgRolesApp) -> None:
    root = await pg_app.login(await pg_app.seed_user("root", role_ids=[SUPER_ADMIN_ROLE_ID]))
    ops = await pg_app.seed_role("运营", "model.read")
    bob = await pg_app.seed_user("bob")
    group = await pg_app.seed_group("研发")
    for subject in (user_of(bob.id), group_of(group.id)):
        resp = await root.post(bindings_url(ops.id), json=subject_body(subject))
        assert resp.status_code == HTTPStatus.NO_CONTENT
    listed = (await root.get(bindings_url(ops.id))).json()
    assert [item["subject"]["name"] for item in listed] == ["bob", "研发"]
    assert [item["granted_by"]["username"] for item in listed] == ["root", "root"]
    assert await pg_app.scalar(bindings_of(ops.id)) == len(listed)

    deleted = await root.delete(role_url(ops.id))
    assert deleted.status_code == HTTPStatus.NO_CONTENT
    assert await pg_app.scalar(bindings_of(ops.id)) == 0
    assert await pg_app.direct_roles(bob.id) == set()


class RendezvousStore(SqlAlchemyIamStore):
    """取超级管理员锁之前先等齐所有并发请求：两边都已读到「还有两个」，再一起去抢锁。

    不这样对齐的话，先到的请求往往在后到的请求计数之前就提交了，测不出锁的作用。
    """

    def __init__(self, session: AsyncSession, barrier: asyncio.Barrier) -> None:
        super().__init__(session)
        self._barrier = barrier

    async def lock_super_admins(self) -> None:
        async with asyncio.timeout(RENDEZVOUS_TIMEOUT_SECONDS):
            await self._barrier.wait()
        await super().lock_super_admins()


async def test_concurrent_mutual_revocation_keeps_one_super_admin(pg_app: PgRolesApp) -> None:
    alice = await pg_app.seed_user("alice", role_ids=[SUPER_ADMIN_ROLE_ID])
    bob = await pg_app.seed_user("bob", role_ids=[SUPER_ADMIN_ROLE_ID])
    alice_client = await pg_app.login(alice)
    bob_client = await pg_app.login(bob)
    barrier = asyncio.Barrier(2)
    pg_app.app.state.iam_store_factory = lambda session: RendezvousStore(session, barrier)
    responses = await asyncio.gather(
        alice_client.delete(binding_url(SUPER_ADMIN_ROLE_ID, user_of(bob.id))),
        bob_client.delete(binding_url(SUPER_ADMIN_ROLE_ID, user_of(alice.id))),
    )
    # 先拿到锁的撤销成功并提交；后拿到锁的重新计数只剩一个，409
    assert sorted(resp.status_code for resp in responses) == [
        HTTPStatus.NO_CONTENT,
        HTTPStatus.CONFLICT,
    ]
    assert {resp.json()["code"] for resp in responses if resp.content} == {"LAST_SUPER_ADMIN"}
    async with pg_app.factory() as session:
        assert await SqlAlchemyIamStore(session).count_active_super_admins() == 1


# ---------------------------------------------------------------- 改权限与分配给部门并发


async def test_widening_and_binding_to_department_cannot_both_pass(
    pg_app: PgRolesApp, pg_engine: AsyncEngine
) -> None:
    """一边给角色加只能授予个人的权限码，一边把它分配给部门：两边都先锁角色行再检查。

    闸门事务先锁住角色行，两个请求都卡在这把锁上才放行。谁先拿到锁不确定，但后拿到锁的一定
    看到前一个已提交的结果：先加了码，分配被 GROUP_BINDING_NOT_ALLOWED 拒绝；先分配了，加码被
    GROUP_BINDING_CONFLICT 拒绝。两边都先检查后写入时，最后部门成员会拿到 iam.user.delete。
    失败审计走独立事务，请求回滚后照样在库里。
    """
    alice = await pg_app.login(await pg_app.seed_user("alice", role_ids=[SUPER_ADMIN_ROLE_ID]))
    bob = await pg_app.login(await pg_app.seed_user("bob", role_ids=[SUPER_ADMIN_ROLE_ID]))
    role = await pg_app.seed_role("销售工具", "agent.create")
    group = await pg_app.seed_group("销售部")

    async def lock_role_row(gate: AsyncSession) -> None:
        await gate.execute(select(RoleTable.id).where(RoleTable.id == role.id).with_for_update())

    widen = {"permissions": ["agent.create", "iam.user.delete"]}
    in_flight, (widened, bound) = await race_behind(
        lock_role_row,
        pg_app.factory,
        pg_engine,
        [
            alice.patch(role_url(role.id), json=widen),
            bob.post(bindings_url(role.id), json=subject_body(group_of(group.id))),
        ],
    )
    assert in_flight == 2, "开闸前两个请求都应卡在角色行锁上，否则不算真正并发"
    widened_first = widened.status_code == HTTPStatus.OK
    if widened_first:
        assert bound.status_code == HTTPStatus.CONFLICT
        loser, action, code = bound, "iam.role.bind", "GROUP_BINDING_NOT_ALLOWED"
    else:
        assert (widened.status_code, bound.status_code) == (
            HTTPStatus.CONFLICT,
            HTTPStatus.NO_CONTENT,
        )
        loser, action, code = widened, "iam.role.update", "GROUP_BINDING_CONFLICT"
    assert loser.json()["code"] == code

    permissions = set(await pg_app.scalar(permissions_of(role.id)))
    group_bindings = await pg_app.scalar(bindings_of(role.id, SubjectType.GROUP))
    assert (permissions, group_bindings) in (
        ({"agent.create", "iam.user.delete"}, 0),
        ({"agent.create"}, 1),
    )
    failure = select(
        AuditLogTable.action, AuditLogTable.resource_id, AuditLogTable.error_code
    ).where(AuditLogTable.outcome == "failure")
    async with pg_app.factory() as session:
        failures = (await session.execute(failure)).all()
    assert [tuple(row) for row in failures] == [(action, role.id, code)]
