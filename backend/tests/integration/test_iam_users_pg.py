"""用户、部门接口跑在真实 PostgreSQL 上：请求级事务、SqlAlchemyIamStore 与审计表一起验证。

- 用户列表的各种筛选与键集翻页（含按部门筛选时包含下级部门）；
- 删除用户：转移资源、删新所有者原有授权、移出部门、删绑定和授权、软删除、审计在同一事务提交；
  后面的步骤失败时整个请求回滚，什么都没改；
- 部门移动后闭包表与上级链一致；移到自己下级时 409，闭包表不变；
- 删除部门时绑定、授权（主体 id 没有外键）同事务删除。

应用按生产方式装配：app.state.db 提供请求级事务，get_iam_store 用 SqlAlchemyIamStore，
get_audit_sink 用 SqlAuditSink；会话存储用 FakeAsyncRedis，资源解析器用内存假实现。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.core.redis import TokenBucketLimiter
from app.iam.permissions import SUPER_ADMIN_ROLE_ID, Level
from app.iam.ports import (
    BindingRecord,
    GrantRecord,
    GroupRecord,
    NewGroup,
    NewRole,
    NewUser,
    UserRecord,
    UserStatus,
)
from app.iam.repo import SqlAlchemyIamStore, ensure_default_roles
from app.iam.resources import ResourceRef, ResourceRegistry
from app.iam.sessions import RedisSessionStore
from app.iam.tables import (
    ResourceGrantTable,
    RoleBindingTable,
    UserGroupClosureTable,
    UserGroupMemberTable,
)
from tests.conftest import FakeAsyncRedis
from tests.helpers.iam_app import BASE_URL, CSRF_HEADERS, FakeResolver, RedisManagerStub
from tests.helpers.iam_users_support import (
    GROUPS_URL,
    KB,
    ROUTERS,
    USERS_URL,
    group_subject,
    group_url,
    user_subject,
    user_url,
)

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class _Database:
    """生产里 app.state.db 是 DatabaseManager；请求级事务与审计独立事务只用到 session_factory。"""

    session_factory: async_sessionmaker[AsyncSession]


class _FailingRevoke:
    """清会话时报错的会话存储（模拟 Redis 故障），其余操作照常。"""

    def __init__(self, inner: RedisSessionStore) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def revoke_user_sessions(
        self, user_id: str, *, except_session_id: str | None = None
    ) -> int:
        raise RuntimeError("会话存储不可用")


@dataclass
class PgUsersApp:
    app: FastAPI
    factory: async_sessionmaker[AsyncSession]
    sessions: RedisSessionStore
    kb: FakeResolver
    cookie_name: str
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    async def seed_user(
        self, username: str, *, role_ids: Collection[str] = (), group_ids: Collection[str] = ()
    ) -> UserRecord:
        async with self.factory() as session:
            store = SqlAlchemyIamStore(session)
            data = NewUser(
                username=username,
                display_name=username,
                password_hash="argon2-hash",
                must_change_password=False,
            )
            user = await store.create_user(data)
            now = datetime.now(UTC)
            bindings = [BindingRecord(rid, user_subject(user.id), None, now) for rid in role_ids]
            await store.add_role_bindings(bindings)
            await store.set_user_groups(user.id, group_ids)
            await session.commit()
        return user

    async def seed_group(self, name: str, parent_id: str | None = None) -> GroupRecord:
        async with self.factory() as session:
            store = SqlAlchemyIamStore(session)
            group = await store.create_group(NewGroup(name=name, parent_id=parent_id))
            await session.commit()
        return group

    async def seed_role(self, name: str, *codes: str) -> str:
        async with self.factory() as session:
            data = NewRole(name=name, description="", permissions=frozenset(codes))
            role = await SqlAlchemyIamStore(session).create_role(data)
            await session.commit()
        return role.id

    async def seed_grant(self, resource_id: str, subject: Any, level: Level) -> None:
        async with self.factory() as session:
            grant = GrantRecord(KB, resource_id, subject, level, None, datetime.now(UTC))
            await SqlAlchemyIamStore(session).upsert_resource_grant(grant)
            await session.commit()

    def client(self, token: str | None = None) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        client = httpx.AsyncClient(transport=transport, base_url=BASE_URL, headers=CSRF_HEADERS)
        if token is not None:
            client.cookies.set(self.cookie_name, token)
        self.clients.append(client)
        return client

    async def login(self, user: UserRecord) -> httpx.AsyncClient:
        token, _ = await self.sessions.create_session(user.id, ip=None, user_agent=None)
        return self.client(token)

    async def scalar(self, stmt: Any) -> Any:
        async with self.factory() as session:
            return (await session.execute(stmt)).scalar_one()

    async def rows(self, stmt: Any) -> set[tuple[Any, ...]]:
        async with self.factory() as session:
            return {tuple(row) for row in (await session.execute(stmt)).all()}

    async def store_call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        """在一个新会话里调一次存储方法，读到的是已提交的数据。"""
        async with self.factory() as session:
            return await getattr(SqlAlchemyIamStore(session), name)(*args, **kwargs)


@pytest.fixture
async def pg_app(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> AsyncIterator[PgUsersApp]:
    async with pg_session_factory() as session:
        await ensure_default_roles(session)
        await session.commit()
    app = FastAPI()
    register_error_handlers(app)
    for router in ROUTERS:
        app.include_router(router)
    redis = FakeAsyncRedis()
    sessions = RedisSessionStore.from_settings(redis, test_settings)
    kb = FakeResolver()
    registry = ResourceRegistry()
    registry.register(KB, lambda _session: kb)
    app.state.settings = test_settings
    app.state.db = _Database(pg_session_factory)
    app.state.iam_store_factory = SqlAlchemyIamStore
    app.state.iam_sessions = sessions
    app.state.iam_resources = registry
    app.state.redis = RedisManagerStub(client=redis, limiter=TokenBucketLimiter(redis))
    harness = PgUsersApp(
        app=app,
        factory=pg_session_factory,
        sessions=sessions,
        kb=kb,
        cookie_name=test_settings.resolved_session_cookie_name(),
    )
    try:
        yield harness
    finally:
        await asyncio.gather(*(client.aclose() for client in harness.clients))


async def root_client(pg_app: PgUsersApp) -> httpx.AsyncClient:
    return await pg_app.login(await pg_app.seed_user("root", role_ids=[SUPER_ADMIN_ROLE_ID]))


def count_where(table: Any, *conditions: Any) -> Any:
    return select(func.count()).select_from(table).where(*conditions)


def audit_actions() -> Any:
    return select(AuditLogTable.action, AuditLogTable.resource_id, AuditLogTable.outcome)


# ---------------------------------------------------------------- 用户列表


async def test_user_list_filters_and_pages(pg_app: PgUsersApp) -> None:
    root_group = await pg_app.seed_group("总部")
    child = await pg_app.seed_group("研发", root_group.id)
    leaf = await pg_app.seed_group("平台", child.id)
    role_id = await pg_app.seed_role("搭建", "knowledge.create")
    client = await root_client(pg_app)
    alice = await pg_app.seed_user("alice", group_ids=[root_group.id])
    bob = await pg_app.seed_user("bob", group_ids=[child.id], role_ids=[role_id])
    carol = await pg_app.seed_user("carol", group_ids=[leaf.id])
    dave = await pg_app.seed_user("dave")
    gone = await pg_app.seed_user("gone", group_ids=[child.id])
    async with pg_app.factory() as session:
        store = SqlAlchemyIamStore(session)
        await store.update_user(dave.id, {"status": UserStatus.DISABLED, "email": "d@x.io"})
        await store.soft_delete_user(gone.id, datetime.now(UTC))
        await session.commit()

    async def names(**params: Any) -> set[str]:
        resp = await client.get(USERS_URL, params=params)
        assert resp.status_code == HTTPStatus.OK, resp.text
        return {item["username"] for item in resp.json()["items"]}

    assert await names(group_id=root_group.id) == {"alice", "bob", "carol"}
    assert await names(group_id=root_group.id, include_descendants="false") == {"alice"}
    assert await names(group_id=child.id) == {"bob", "carol"}
    assert await names(group_id=leaf.id) == {"carol"}
    assert await names(status="disabled") == {"dave"}
    assert await names(q="D@X") == {"dave"}
    assert await names(role_id=role_id) == {"bob"}
    assert await names(role_id=role_id, group_id=leaf.id) == set()
    assert await names() == {"root", "alice", "bob", "carol", "dave"}

    by_id = (await client.get(USERS_URL, params={"group_id": child.id})).json()["items"]
    bob_out = next(item for item in by_id if item["id"] == bob.id)
    assert bob_out["groups"] == [{"id": child.id, "name": "研发"}]
    assert [role["id"] for role in bob_out["roles"]] == [role_id]

    members = [alice, bob, carol]
    expected = [u.id for u in sorted(members, key=lambda u: (u.created_at, u.id), reverse=True)]
    seen: list[str] = []
    params: dict[str, Any] = {"group_id": root_group.id, "limit": 2}
    while True:
        page = (await client.get(USERS_URL, params=params)).json()
        assert (page["total"], page["total_capped"]) == (3, False)
        seen += [item["id"] for item in page["items"]]
        if not page["has_more"]:
            break
        params = {**params, "cursor": page["next_cursor"]}
    assert seen == expected


# ---------------------------------------------------------------- 删除用户


async def _delete_fixture(pg_app: PgUsersApp) -> dict[str, Any]:
    team = await pg_app.seed_group("研发")
    role_id = await pg_app.seed_role("运营", "iam.user.read")
    bob = await pg_app.seed_user("bob", group_ids=[team.id], role_ids=[role_id])
    carol = await pg_app.seed_user("carol")
    pg_app.kb.add(ResourceRef(KB, "kb_1", bob.id, "知识库一"))
    pg_app.kb.add(ResourceRef(KB, "kb_2", bob.id, "知识库二"))
    await pg_app.seed_grant("kb_1", user_subject(carol.id), Level.EDIT)
    await pg_app.seed_grant("kb_1", group_subject(team.id), Level.USE)
    await pg_app.seed_grant("kb_other", user_subject(bob.id), Level.VIEW)
    token, _ = await pg_app.sessions.create_session(bob.id, ip=None, user_agent=None)
    return {"team": team, "role_id": role_id, "bob": bob, "carol": carol, "token": token}


async def _bob_traces(pg_app: PgUsersApp, bob_id: str, carol_id: str) -> dict[str, int]:
    return {
        "members": await pg_app.scalar(
            count_where(UserGroupMemberTable, UserGroupMemberTable.user_id == bob_id)
        ),
        "bindings": await pg_app.scalar(
            count_where(RoleBindingTable, RoleBindingTable.subject_id == bob_id)
        ),
        "grants": await pg_app.scalar(
            count_where(ResourceGrantTable, ResourceGrantTable.subject_id == bob_id)
        ),
        "carol_grants": await pg_app.scalar(
            count_where(ResourceGrantTable, ResourceGrantTable.subject_id == carol_id)
        ),
    }


async def test_delete_user_commits_every_step_together(pg_app: PgUsersApp) -> None:
    client = await root_client(pg_app)
    seeded = await _delete_fixture(pg_app)
    bob, carol = seeded["bob"], seeded["carol"]

    resp = await client.delete(user_url(bob.id), params={"transfer_to": carol.id})
    assert resp.status_code == HTTPStatus.NO_CONTENT, resp.text
    assert {rid: ref.owner_id for rid, ref in pg_app.kb.refs.items()} == {
        "kb_1": carol.id,
        "kb_2": carol.id,
    }
    traces = await _bob_traces(pg_app, bob.id, carol.id)
    assert traces == {"members": 0, "bindings": 0, "grants": 0, "carol_grants": 0}
    # 部门在 kb_1 上的授权不受影响
    assert await pg_app.scalar(count_where(ResourceGrantTable)) == 1
    assert await pg_app.store_call("get_user", bob.id) is None
    [deleted] = await pg_app.store_call("list_users_by_ids", [bob.id], include_deleted=True)
    assert deleted.deleted_at is not None
    assert await pg_app.sessions.list_user_sessions(bob.id) == []
    assert ("iam.user.delete", bob.id, "success") in await pg_app.rows(audit_actions())
    summary = await pg_app.scalar(
        select(AuditLogTable.summary).where(AuditLogTable.action == "iam.user.delete")
    )
    assert summary == {
        "username": "bob",
        "transfer_to": carol.id,
        "transferred": {"knowledge_base": 2},
        "revoked_sessions": 1,
    }
    # 软删除后用户名可以复用
    resp = await client.post(USERS_URL, json={"username": "bob", "display_name": "新 Bob"})
    assert resp.status_code == HTTPStatus.CREATED, resp.text


async def test_delete_user_rolls_back_when_a_later_step_fails(pg_app: PgUsersApp) -> None:
    client = await root_client(pg_app)
    seeded = await _delete_fixture(pg_app)
    bob, carol = seeded["bob"], seeded["carol"]
    before = await _bob_traces(pg_app, bob.id, carol.id)
    assert before == {"members": 1, "bindings": 1, "grants": 1, "carol_grants": 1}
    pg_app.app.state.iam_sessions = _FailingRevoke(pg_app.sessions)

    resp = await client.delete(user_url(bob.id), params={"transfer_to": carol.id})
    assert resp.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    # 软删除、移出部门、删绑定和授权都在清会话之前写入，现在全部回滚
    assert await _bob_traces(pg_app, bob.id, carol.id) == before
    stored = await pg_app.store_call("get_user", bob.id)
    assert stored is not None
    assert stored.deleted_at is None
    actions = {action for action, _, _ in await pg_app.rows(audit_actions())}
    assert "iam.user.delete" not in actions


async def test_delete_with_resources_and_no_transfer_changes_nothing(pg_app: PgUsersApp) -> None:
    client = await root_client(pg_app)
    seeded = await _delete_fixture(pg_app)
    bob, carol = seeded["bob"], seeded["carol"]
    before = await _bob_traces(pg_app, bob.id, carol.id)
    resp = await client.delete(user_url(bob.id))
    assert resp.status_code == HTTPStatus.CONFLICT
    assert resp.json()["code"] == "TRANSFER_REQUIRED"
    assert await _bob_traces(pg_app, bob.id, carol.id) == before
    assert len(await pg_app.sessions.list_user_sessions(bob.id)) == 1


# ---------------------------------------------------------------- 部门


def closure_query() -> Any:
    closure = UserGroupClosureTable
    return select(closure.ancestor_id, closure.descendant_id, closure.depth)


def expected_closure(groups: list[GroupRecord]) -> set[tuple[Any, ...]]:
    """按上级链推出应有的全部 (祖先, 后代, 深度)。"""
    parents = {group.id: group.parent_id for group in groups}
    paths: set[tuple[Any, ...]] = set()
    for group_id in parents:
        current: str | None = group_id
        depth = 0
        while current is not None:
            paths.add((current, group_id, depth))
            current, depth = parents[current], depth + 1
    return paths


async def assert_closure_consistent(pg_app: PgUsersApp) -> None:
    groups = await pg_app.store_call("list_groups")
    assert await pg_app.rows(closure_query()) == expected_closure(groups)


async def test_group_moves_keep_closure_table_consistent(pg_app: PgUsersApp) -> None:
    client = await root_client(pg_app)

    async def create(name: str, parent_id: str | None = None) -> str:
        resp = await client.post(GROUPS_URL, json={"name": name, "parent_id": parent_id})
        assert resp.status_code == HTTPStatus.CREATED, resp.text
        group_id: str = resp.json()["id"]
        return group_id

    hq = await create("总部")
    dev = await create("研发", hq)
    platform = await create("平台", dev)
    infra = await create("基础", platform)
    sales = await create("销售")
    member = await pg_app.seed_user("alice", group_ids=[infra])
    await assert_closure_consistent(pg_app)

    resp = await client.patch(group_url(dev), json={"parent_id": sales})
    assert resp.status_code == HTTPStatus.OK, resp.text
    await assert_closure_consistent(pg_app)
    params = {"include_descendants": "true"}
    moved = (await client.get(group_url(sales, "members"), params=params)).json()
    assert [item["id"] for item in moved["items"]] == [member.id]
    left = (await client.get(group_url(hq, "members"), params=params)).json()
    assert left["items"] == []

    resp = await client.patch(group_url(platform), json={"parent_id": None})
    assert resp.status_code == HTTPStatus.OK, resp.text
    assert resp.json()["parent_id"] is None
    await assert_closure_consistent(pg_app)

    before = await pg_app.rows(closure_query())
    resp = await client.patch(group_url(platform), json={"parent_id": infra})
    assert resp.status_code == HTTPStatus.CONFLICT
    assert resp.json()["code"] == "GROUP_CYCLE"
    assert await pg_app.rows(closure_query()) == before
    moves = [row for row in await pg_app.rows(audit_actions()) if row[0] == "iam.group.move"]
    assert sorted(row[1] for row in moves) == sorted([dev, platform])


async def test_group_delete_drops_its_bindings_and_grants(pg_app: PgUsersApp) -> None:
    client = await root_client(pg_app)
    group = await pg_app.seed_group("研发")
    role_id = await pg_app.seed_role("搭建", "knowledge.create")
    async with pg_app.factory() as session:
        binding = BindingRecord(role_id, group_subject(group.id), None, datetime.now(UTC))
        await SqlAlchemyIamStore(session).add_role_bindings([binding])
        await session.commit()
    await pg_app.seed_grant("kb_1", group_subject(group.id), Level.EDIT)

    resp = await client.delete(group_url(group.id))
    assert resp.status_code == HTTPStatus.NO_CONTENT, resp.text
    subject_rows = RoleBindingTable.subject_id == group.id
    assert await pg_app.scalar(count_where(RoleBindingTable, subject_rows)) == 0
    grant_rows = ResourceGrantTable.subject_id == group.id
    assert await pg_app.scalar(count_where(ResourceGrantTable, grant_rows)) == 0
    assert await pg_app.store_call("get_group", group.id) is None
    assert ("iam.group.delete", group.id, "success") in await pg_app.rows(audit_actions())
