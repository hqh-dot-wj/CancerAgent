"""部门接口在真实 PostgreSQL 上的并发与审计（设计 2.7）。

- 两个请求同时互相移动（甲移到乙下、乙移到甲下）：都先取部门树锁再读子树，后拿到锁的按前一个
  提交后的树判断，409 GROUP_CYCLE，不会撞上闭包表主键冲突变成 500；闭包表始终与上级链一致；
- 移动的审计摘要带上整棵子树的成员数（去重）；移动自己所在部门被拒绝时，拒绝审计照样落库。

应用按生产方式装配：app.state.db 提供请求级事务，get_iam_store 用 SqlAlchemyIamStore，
get_audit_sink 用 SqlAuditSink；只有会话存储用 FakeAsyncRedis。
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
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.core.redis import TokenBucketLimiter
from app.iam.api.groups import router
from app.iam.permissions import SUPER_ADMIN_ROLE_ID
from app.iam.ports import BindingRecord, GroupRecord, NewGroup, NewRole, NewUser, UserRecord
from app.iam.repo import SqlAlchemyIamStore, ensure_default_roles
from app.iam.repo._common import take_xact_lock
from app.iam.repo.groups import GROUP_TREE_LOCK_KEY
from app.iam.sessions import RedisSessionStore
from app.iam.tables import UserGroupClosureTable
from tests.conftest import FakeAsyncRedis
from tests.helpers.iam_app import BASE_URL, CSRF_HEADERS, RedisManagerStub
from tests.helpers.iam_users_support import GROUP_ADMIN, group_url, user_subject
from tests.helpers.pg_race import race_behind

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class _Database:
    """生产里 app.state.db 是 DatabaseManager；请求级事务与审计独立事务只用到 session_factory。"""

    session_factory: async_sessionmaker[AsyncSession]


@dataclass
class PgGroupsApp:
    app: FastAPI
    factory: async_sessionmaker[AsyncSession]
    sessions: RedisSessionStore
    cookie_name: str
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    async def seed_user(
        self,
        username: str,
        *,
        role_ids: Collection[str] = (),
        group_ids: Collection[str] = (),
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

    async def seed_role(self, name: str, *codes: str) -> str:
        async with self.factory() as session:
            data = NewRole(name=name, description="", permissions=frozenset(codes))
            role = await SqlAlchemyIamStore(session).create_role(data)
            await session.commit()
        return role.id

    async def seed_group(self, name: str, parent_id: str | None = None) -> GroupRecord:
        async with self.factory() as session:
            group = await SqlAlchemyIamStore(session).create_group(
                NewGroup(name=name, parent_id=parent_id)
            )
            await session.commit()
        return group

    async def login(self, user: UserRecord) -> httpx.AsyncClient:
        token, _ = await self.sessions.create_session(user.id, ip=None, user_agent=None)
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        client = httpx.AsyncClient(transport=transport, base_url=BASE_URL, headers=CSRF_HEADERS)
        client.cookies.set(self.cookie_name, token)
        self.clients.append(client)
        return client

    async def parents(self) -> dict[str, str | None]:
        async with self.factory() as session:
            groups = await SqlAlchemyIamStore(session).list_groups()
        return {group.id: group.parent_id for group in groups}

    async def closure(self) -> set[tuple[str, str, int]]:
        closure = UserGroupClosureTable
        stmt = select(closure.ancestor_id, closure.descendant_id, closure.depth)
        async with self.factory() as session:
            return {(a, d, depth) for a, d, depth in (await session.execute(stmt)).all()}

    async def audit_rows(self, action: str) -> list[tuple[str | None, str | None, Any]]:
        """某个动作的审计：（资源 id, 错误码, 摘要）。"""
        stmt = select(
            AuditLogTable.resource_id, AuditLogTable.error_code, AuditLogTable.summary
        ).where(AuditLogTable.action == action)
        async with self.factory() as session:
            return [tuple(row) for row in (await session.execute(stmt)).all()]


@pytest.fixture
async def pg_app(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> AsyncIterator[PgGroupsApp]:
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
    harness = PgGroupsApp(
        app=app,
        factory=pg_session_factory,
        sessions=sessions,
        cookie_name=test_settings.resolved_session_cookie_name(),
    )
    try:
        yield harness
    finally:
        await asyncio.gather(*(client.aclose() for client in harness.clients))


def expected_closure(parents: dict[str, str | None]) -> set[tuple[str, str, int]]:
    """按上级链推出应有的全部（祖先, 后代, 深度）。"""
    paths: set[tuple[str, str, int]] = set()
    for group_id in parents:
        current: str | None = group_id
        depth = 0
        while current is not None:
            paths.add((current, group_id, depth))
            current, depth = parents[current], depth + 1
    return paths


async def lock_group_tree(gate: AsyncSession) -> None:
    await take_xact_lock(gate, GROUP_TREE_LOCK_KEY)


async def test_concurrent_mutual_moves_end_in_one_move_and_409(
    pg_app: PgGroupsApp, pg_engine: AsyncEngine
) -> None:
    root = await pg_app.seed_user("root", role_ids=[SUPER_ADMIN_ROLE_ID])
    first, second = await pg_app.login(root), await pg_app.login(root)
    a = await pg_app.seed_group("甲")
    b = await pg_app.seed_group("乙")

    in_flight, responses = await race_behind(
        lock_group_tree,
        pg_app.factory,
        pg_engine,
        [
            first.patch(group_url(a.id), json={"parent_id": b.id}),
            second.patch(group_url(b.id), json={"parent_id": a.id}),
        ],
    )
    assert in_flight == 2, "开闸前两个移动都应卡在部门树锁上，否则不算真正并发"
    statuses = sorted(resp.status_code for resp in responses)
    assert statuses == [HTTPStatus.OK, HTTPStatus.CONFLICT]
    [loser] = [resp for resp in responses if resp.status_code == HTTPStatus.CONFLICT]
    assert loser.json()["code"] == "GROUP_CYCLE"

    parents = await pg_app.parents()
    assert parents in ({a.id: b.id, b.id: None}, {a.id: None, b.id: a.id})
    assert await pg_app.closure() == expected_closure(parents)
    assert len(await pg_app.audit_rows("iam.group.move")) == 1


async def test_move_audit_counts_subtree_members(pg_app: PgGroupsApp) -> None:
    root = await pg_app.login(await pg_app.seed_user("root", role_ids=[SUPER_ADMIN_ROLE_ID]))
    hq = await pg_app.seed_group("总部")
    sales = await pg_app.seed_group("销售部", hq.id)
    east = await pg_app.seed_group("华东组", sales.id)
    other = await pg_app.seed_group("研发")
    await pg_app.seed_user("both", group_ids=[sales.id, east.id])
    await pg_app.seed_user("seller", group_ids=[sales.id])
    await pg_app.seed_user("eastern", group_ids=[east.id])
    await pg_app.seed_user("outsider", group_ids=[hq.id])

    resp = await root.patch(group_url(sales.id), json={"parent_id": other.id})
    assert resp.status_code == HTTPStatus.OK, resp.text
    [(resource_id, error_code, summary)] = await pg_app.audit_rows("iam.group.move")
    assert (resource_id, error_code) == (sales.id, None)
    assert summary == {
        "fields": ["parent_id"],
        "before": {"parent_id": hq.id},
        "after": {"parent_id": other.id},
        "affected_members": 3,
    }


async def test_moving_own_group_is_denied_and_the_denial_persists(pg_app: PgGroupsApp) -> None:
    hq = await pg_app.seed_group("总部")
    sales = await pg_app.seed_group("销售部", hq.id)
    other = await pg_app.seed_group("研发")
    role_id = await pg_app.seed_role("组管理", *GROUP_ADMIN)
    actor = await pg_app.login(
        await pg_app.seed_user("admin", role_ids=[role_id], group_ids=[sales.id])
    )

    resp = await actor.patch(group_url(hq.id), json={"parent_id": other.id})
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert resp.json()["code"] == "SELF_MODIFICATION_FORBIDDEN"
    assert (await pg_app.parents())[hq.id] is None
    [(resource_id, error_code, summary)] = await pg_app.audit_rows("authz.denied")
    assert (resource_id, error_code) == (hq.id, "SELF_MODIFICATION_FORBIDDEN")
    assert summary["own_group_ids"] == [sales.id]
    assert await pg_app.audit_rows("iam.group.move") == []
