"""登录与命令行账号操作在真实 PostgreSQL 上的行为。

登录失败分支 return problem 响应而不是抛异常：这里走真实的请求级事务（open_request_session）
和 SqlAlchemyIamStore、SqlAuditSink，确认失败次数、锁定状态与审计行确实提交进了数据库。
会话与限流用 FakeAsyncRedis。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

import cli
from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.core.csrf import CSRFMiddleware
from app.core.errors import register_error_handlers
from app.core.redis import TokenBucketLimiter
from app.iam.api.auth import router
from app.iam.auth_limits import (
    LOGIN_BUCKET_CAPACITY,
    LOGIN_BUCKET_PREFIX,
    LOGIN_REFILL_SECONDS,
)
from app.iam.bootstrap import BootstrapError
from app.iam.passwords import hash_password, verify_password
from app.iam.ports import NewUser, SessionRecord, UserRecord
from app.iam.principal import load_effective_access
from app.iam.repo import SqlAlchemyIamStore, ensure_default_roles
from app.iam.sessions import RedisSessionStore
from app.iam.tables import UserTable
from tests.conftest import FakeAsyncRedis
from tests.helpers.iam_app import CSRF_HEADERS, TEST_CLIENT_IP, RedisManagerStub
from tests.helpers.iam_auth_support import (
    ME_URL,
    NEW_PASSWORD,
    PASSWORD,
    PASSWORD_URL,
    WRONG_PASSWORD,
    post_login,
    session_cookies,
)

pytestmark = pytest.mark.integration

MAX_FAILURES = 3
LOCK_WAITERS = text("SELECT count(DISTINCT pid) FROM pg_locks WHERE NOT granted")
RACE_TIMEOUT_SECONDS = 10
RACE_POLL_SECONDS = 0.01


@dataclass
class PgAuthApp:
    client: httpx.AsyncClient
    sessions: RedisSessionStore
    limiter: TokenBucketLimiter
    factory: async_sessionmaker[AsyncSession]
    settings: Settings


@pytest.fixture
async def pg_app(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> AsyncIterator[PgAuthApp]:
    """与 main.py 相同的装配：真实请求级事务、SQL 存储、SQL 审计。"""
    settings = test_settings.model_copy(update={"login_max_failures": MAX_FAILURES})
    redis = FakeAsyncRedis()
    sessions = RedisSessionStore.from_settings(redis, settings)
    limiter = TokenBucketLimiter(redis)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.add_middleware(CSRFMiddleware, allowed_origins=settings.cors_origin_list())
    app.state.settings = settings
    app.state.db = SimpleNamespace(session_factory=pg_session_factory)
    app.state.iam_store_factory = SqlAlchemyIamStore
    app.state.iam_sessions = sessions
    app.state.redis = RedisManagerStub(client=redis, limiter=limiter)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", headers=CSRF_HEADERS
    ) as client:
        yield PgAuthApp(
            client=client,
            sessions=sessions,
            limiter=limiter,
            factory=pg_session_factory,
            settings=settings,
        )


async def seed_roles(factory: async_sessionmaker[AsyncSession]) -> None:
    """生产库的种子角色由迁移写入；测试库按元数据建表，这里补上。"""
    async with factory() as session:
        await ensure_default_roles(session)
        await session.commit()


async def seed_user(
    factory: async_sessionmaker[AsyncSession], username: str, *, must_change: bool = False
) -> UserRecord:
    async with factory() as session:
        user = await SqlAlchemyIamStore(session).create_user(
            NewUser(
                username=username,
                display_name=username,
                password_hash=await hash_password(PASSWORD),
                must_change_password=must_change,
            )
        )
        await session.commit()
    return user


async def load_user(factory: async_sessionmaker[AsyncSession], user_id: str) -> UserRecord:
    async with factory() as session:
        user = await SqlAlchemyIamStore(session).get_user(user_id)
    assert user is not None
    return user


async def audit_rows(factory: async_sessionmaker[AsyncSession], action: str) -> list[AuditLogTable]:
    async with factory() as session:
        result = await session.execute(
            select(AuditLogTable)
            .where(AuditLogTable.action == action)
            .order_by(AuditLogTable.at, AuditLogTable.id)
        )
        return list(result.scalars().all())


async def wait_until_blocked(engine: AsyncEngine, racing: asyncio.Future[Any]) -> None:
    """轮询到有一个后端在等锁；被测的那一方提前结束，说明它没被行锁挡住，直接判失败。

    等的是数据库里的状态，进程内没有可以 await 的事件，只能隔一小段时间查一次。
    """
    async with asyncio.timeout(RACE_TIMEOUT_SECONDS):
        while True:
            async with engine.connect() as conn:
                waiting = int((await conn.execute(LOCK_WAITERS)).scalar_one())
            if waiting:
                return
            assert not racing.done(), "本该等行锁的一方提前结束了"
            await asyncio.sleep(RACE_POLL_SECONDS)


# ---------------------------------------------------------------- 登录


async def test_failed_logins_commit_failure_count_and_audit(pg_app: PgAuthApp) -> None:
    user = await seed_user(pg_app.factory, "alice")

    wrong = await post_login(pg_app.client, "alice", WRONG_PASSWORD)
    assert (wrong.status_code, wrong.json()["code"]) == (
        HTTPStatus.UNAUTHORIZED,
        "INVALID_CREDENTIALS",
    )
    assert (await load_user(pg_app.factory, user.id)).failed_login_count == 1

    unknown = await post_login(pg_app.client, "nobody", WRONG_PASSWORD)
    assert unknown.json() == wrong.json()

    rows = await audit_rows(pg_app.factory, "auth.login")
    assert [(r.outcome, r.error_code, r.actor_type, r.actor_id) for r in rows] == [
        ("failure", "INVALID_CREDENTIALS", "user", user.id),
        ("failure", "INVALID_CREDENTIALS", "anonymous", None),
    ]
    assert rows[0].summary == {"username": "alice", "failed_attempts": 1, "locked": False}
    assert rows[1].summary == {"username": "nobody"}
    assert {r.ip for r in rows} == {TEST_CLIENT_IP}


async def test_lockout_is_committed_and_blocks_correct_password(pg_app: PgAuthApp) -> None:
    user = await seed_user(pg_app.factory, "alice")
    for _ in range(MAX_FAILURES):
        resp = await post_login(pg_app.client, "alice", WRONG_PASSWORD)
        assert resp.status_code == HTTPStatus.UNAUTHORIZED

    locked = await load_user(pg_app.factory, user.id)
    assert locked.failed_login_count == 0
    assert locked.locked_until is not None
    assert locked.locked_until > datetime.now(UTC)

    resp = await post_login(pg_app.client, "alice", PASSWORD)
    assert (resp.status_code, resp.json()["code"]) == (
        HTTPStatus.TOO_MANY_REQUESTS,
        "ACCOUNT_LOCKED",
    )
    rows = await audit_rows(pg_app.factory, "auth.login")
    assert [r.error_code for r in rows] == ["INVALID_CREDENTIALS"] * MAX_FAILURES + [
        "ACCOUNT_LOCKED"
    ]
    assert rows[MAX_FAILURES - 1].summary["locked"] is True


async def test_locked_account_audit_is_throttled_and_survives_the_row_lock(
    pg_app: PgAuthApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """查到用户后才被锁上：占名额那条语句锁住了这一行再判已锁定。锁定分支的审计走独立事务
    （按账号每分钟一条），不能被请求事务持有的行锁卡住，也要真正落库。"""
    user = await seed_user(pg_app.factory, "alice")
    lookup = SqlAlchemyIamStore.get_user_by_username

    async def locked_after_lookup(store: SqlAlchemyIamStore, username: str) -> UserRecord | None:
        found = await lookup(store, username)
        async with pg_app.factory() as other:
            until = datetime.now(UTC) + timedelta(minutes=5)
            await SqlAlchemyIamStore(other).update_user(user.id, {"locked_until": until})
            await other.commit()
        return found

    monkeypatch.setattr(SqlAlchemyIamStore, "get_user_by_username", locked_after_lookup)
    for _ in range(2):
        async with asyncio.timeout(RACE_TIMEOUT_SECONDS):
            resp = await post_login(pg_app.client, "alice", PASSWORD)
        assert (resp.status_code, resp.json()["code"]) == (
            HTTPStatus.TOO_MANY_REQUESTS,
            "ACCOUNT_LOCKED",
        )
    [row] = await audit_rows(pg_app.factory, "auth.login")
    assert (row.error_code, row.actor_id, row.summary) == (
        "ACCOUNT_LOCKED",
        user.id,
        {"username": "alice"},
    )
    assert (await load_user(pg_app.factory, user.id)).failed_login_count == 0


async def test_rate_limited_login_audit_survives_in_its_own_transaction(
    pg_app: PgAuthApp,
) -> None:
    """限流分支走 record_denied（独立事务、按 IP 每分钟一条），也要真正落库。"""
    for _ in range(LOGIN_BUCKET_CAPACITY):
        await pg_app.limiter.consume(
            f"{LOGIN_BUCKET_PREFIX}{TEST_CLIENT_IP}",
            capacity=LOGIN_BUCKET_CAPACITY,
            refill_rate_per_sec=1 / LOGIN_REFILL_SECONDS,
        )
    for _ in range(2):
        resp = await post_login(pg_app.client, "alice", PASSWORD)
        assert (resp.status_code, resp.json()["code"]) == (
            HTTPStatus.TOO_MANY_REQUESTS,
            "TOO_MANY_ATTEMPTS",
        )
    [row] = await audit_rows(pg_app.factory, "auth.login")
    assert (row.outcome, row.error_code, row.actor_type) == (
        "failure",
        "TOO_MANY_ATTEMPTS",
        "anonymous",
    )
    assert row.summary == {"username": "alice"}


async def test_login_racing_an_uncommitted_password_change_checks_the_new_hash(
    pg_app: PgAuthApp, pg_engine: AsyncEngine
) -> None:
    """改密已 UPDATE、还没提交时用旧密码登录：查用户读到的是旧行，占名额要等改密提交，
    拿到的已是新哈希，旧密码登录失败。修复前用的是查用户时的旧哈希：登录成功，
    而且会话建在改密吊销全部会话之后，再也吊销不到。"""
    user = await seed_user(pg_app.factory, "alice")
    new_hash = await hash_password(NEW_PASSWORD)
    async with pg_app.factory() as change:
        await SqlAlchemyIamStore(change).update_user(user.id, {"password_hash": new_hash})
        login = asyncio.create_task(post_login(pg_app.client, "alice", PASSWORD))
        await wait_until_blocked(pg_engine, login)
        revoked = await pg_app.sessions.revoke_user_sessions(user.id)
        await change.commit()
    resp = await login

    assert (resp.status_code, resp.json()["code"]) == (
        HTTPStatus.UNAUTHORIZED,
        "INVALID_CREDENTIALS",
    )
    assert session_cookies(resp) == []
    assert revoked == 0
    assert await pg_app.sessions.list_user_sessions(user.id) == []
    current = await load_user(pg_app.factory, user.id)
    assert (current.password_hash, current.failed_login_count) == (new_hash, 1)
    [row] = await audit_rows(pg_app.factory, "auth.login")
    assert row.summary == {"username": "alice", "failed_attempts": 1, "locked": False}


async def test_password_change_waiting_on_a_login_revokes_the_new_session(
    pg_app: PgAuthApp, pg_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """反过来：登录已锁住这一行、正在建会话时改密，改密的 UPDATE 要等登录提交；
    登录提交前会话已建好，改密随后吊销全部会话时就带上了它。"""
    user = await seed_user(pg_app.factory, "alice")
    new_hash = await hash_password(NEW_PASSWORD)
    entered, release = asyncio.Event(), asyncio.Event()
    create_session = pg_app.sessions.create_session

    async def gated(user_id: str, **kwargs: Any) -> tuple[str, SessionRecord]:
        entered.set()
        await release.wait()
        return await create_session(user_id, **kwargs)

    async def change_password() -> int:
        async with pg_app.factory() as change:
            await SqlAlchemyIamStore(change).update_user(user.id, {"password_hash": new_hash})
            revoked = await pg_app.sessions.revoke_user_sessions(user.id)
            await change.commit()
        return revoked

    monkeypatch.setattr(pg_app.sessions, "create_session", gated)
    login = asyncio.create_task(post_login(pg_app.client, "alice", PASSWORD))
    async with asyncio.timeout(RACE_TIMEOUT_SECONDS):
        await entered.wait()
    change = asyncio.create_task(change_password())
    await wait_until_blocked(pg_engine, change)
    release.set()
    resp = await login

    assert resp.status_code == HTTPStatus.OK
    [cookie] = session_cookies(resp)
    assert await change == 1
    assert await pg_app.sessions.resolve_session(cookie.value) is None
    assert (await load_user(pg_app.factory, user.id)).password_hash == new_hash


async def test_successful_login_commits_login_info_and_session_resolves(
    pg_app: PgAuthApp,
) -> None:
    await seed_roles(pg_app.factory)
    user = await seed_user(pg_app.factory, "alice")
    await post_login(pg_app.client, "alice", WRONG_PASSWORD)

    resp = await post_login(pg_app.client, "alice", PASSWORD)
    assert resp.status_code == HTTPStatus.OK
    current = await load_user(pg_app.factory, user.id)
    assert (current.failed_login_count, current.locked_until) == (0, None)
    assert current.last_login_at is not None
    assert current.last_login_ip == TEST_CLIENT_IP

    me = await pg_app.client.get(ME_URL)
    assert me.status_code == HTTPStatus.OK
    assert me.json()["user"]["id"] == user.id
    outcomes = [r.outcome for r in await audit_rows(pg_app.factory, "auth.login")]
    assert outcomes == ["failure", "success"]


async def test_password_change_commits_new_hash_and_audit(pg_app: PgAuthApp) -> None:
    user = await seed_user(pg_app.factory, "alice", must_change=True)
    assert (await post_login(pg_app.client, "alice", PASSWORD)).status_code == HTTPStatus.OK

    resp = await pg_app.client.post(
        PASSWORD_URL, json={"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    )
    assert resp.status_code == HTTPStatus.NO_CONTENT
    current = await load_user(pg_app.factory, user.id)
    assert current.must_change_password is False
    assert current.password_hash is not None
    assert await verify_password(current.password_hash, NEW_PASSWORD)
    async with pg_app.factory() as session:
        changed_at = await session.scalar(
            select(UserTable.password_changed_at).where(UserTable.id == user.id)
        )
    assert changed_at is not None
    [row] = await audit_rows(pg_app.factory, "auth.password.change")
    assert (row.outcome, row.actor_id) == ("success", user.id)
    assert (await pg_app.client.get(ME_URL)).status_code == HTTPStatus.OK


# ---------------------------------------------------------------- 命令行


async def test_create_superadmin_command_on_pg(pg_app: PgAuthApp) -> None:
    await seed_roles(pg_app.factory)
    min_length = pg_app.settings.password_min_length

    user, initial = await cli.execute_account_command(
        cli.CREATE_SUPERADMIN,
        username="Root",
        display_name="超级管理员",
        session_factory=pg_app.factory,
        sessions=pg_app.sessions,
        min_length=min_length,
    )

    async with pg_app.factory() as session:
        store = SqlAlchemyIamStore(session)
        stored = await store.get_user_by_username("root")
        assert stored is not None
        assert (stored.id, stored.display_name, stored.must_change_password) == (
            user.id,
            "超级管理员",
            True,
        )
        assert (await load_effective_access(store, stored.id)).is_super_admin is True
        assert await store.count_active_super_admins() == 1
    [row] = await audit_rows(pg_app.factory, "iam.bootstrap.super_admin")
    assert (row.actor_type, row.actor_id, row.resource_id) == ("system", None, user.id)
    assert initial not in str(row.summary)

    with pytest.raises(BootstrapError, match="用户名已存在"):
        await cli.execute_account_command(
            cli.CREATE_SUPERADMIN,
            username="root",
            display_name=None,
            session_factory=pg_app.factory,
            sessions=pg_app.sessions,
            min_length=min_length,
        )

    resp = await post_login(pg_app.client, "root", initial)
    assert resp.status_code == HTTPStatus.OK
    assert (resp.json()["is_super_admin"], resp.json()["must_change_password"]) == (True, True)


async def test_create_superadmin_command_requires_migration(pg_app: PgAuthApp) -> None:
    with pytest.raises(BootstrapError, match="alembic upgrade head"):
        await cli.execute_account_command(
            cli.CREATE_SUPERADMIN,
            username="root",
            display_name=None,
            session_factory=pg_app.factory,
            sessions=pg_app.sessions,
            min_length=pg_app.settings.password_min_length,
        )
    async with pg_app.factory() as session:
        assert await SqlAlchemyIamStore(session).get_user_by_username("root") is None


async def test_reset_password_command_on_pg(pg_app: PgAuthApp) -> None:
    user = await seed_user(pg_app.factory, "alice")
    for _ in range(MAX_FAILURES):
        await post_login(pg_app.client, "alice", WRONG_PASSWORD)
    token, _ = await pg_app.sessions.create_session(user.id, ip=None, user_agent=None)

    updated, initial = await cli.execute_account_command(
        cli.RESET_COMMAND,
        username="alice",
        display_name=None,
        session_factory=pg_app.factory,
        sessions=pg_app.sessions,
        min_length=pg_app.settings.password_min_length,
    )

    current = await load_user(pg_app.factory, user.id)
    assert (current.failed_login_count, current.locked_until) == (0, None)
    assert current.must_change_password is True
    assert current.password_hash == updated.password_hash
    assert current.password_hash is not None
    assert await verify_password(current.password_hash, initial)
    assert await pg_app.sessions.resolve_session(token) is None
    [row] = await audit_rows(pg_app.factory, "iam.user.reset_password")
    assert (row.actor_type, row.resource_id, row.summary) == (
        "system",
        user.id,
        {"revoked_sessions": 1},
    )
    assert (await post_login(pg_app.client, "alice", initial)).status_code == HTTPStatus.OK
