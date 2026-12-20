"""整机装配的端到端：迁移建出的真实 PostgreSQL + 真实 Redis，跑 create_app 的完整 lifespan。

其他用例各自手搭应用、会话用 FakeAsyncRedis；这里验证的是装配本身：
迁移 → 命令行建超管 → 首次登录改密 → 部门继承权限 → 停用即下线 → 锁定 → CSRF → 审计导出。
每个用例都先用命令行重置超管密码再登录，所以与执行顺序无关；名称都带随机后缀，互不冲突。
Redis 来源：环境变量 TEST_REDIS_URL → testcontainers 拉起 redis 容器。
"""

from __future__ import annotations

import asyncio
import os
import secrets
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.pool import NullPool

import cli
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.redis import RedisManager
from app.iam.permissions import PERMISSION_CODES
from app.iam.sessions import RedisSessionStore
from app.main import create_app

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
REDIS_IMAGE = "redis:7-alpine"
REDIS_PORT = 6379
ROOT = "root"
MAX_FAILURES = 3
OCTET = 256
IP_TAIL_OCTETS = 3
SECRET_LENGTH = 40
PASSWORD_ENTROPY_BYTES = 18
CLIENT_PORT = 50000
BASE_URL = "http://localhost"
AUTH = "/api/auth/v1"
IAM = "/api/admin/v1/iam"
AUDIT = "/api/admin/v1/audit/logs"
CSRF_HEADER = {"X-Requested-With": "fetch"}
INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
UTF8_BOM = "\ufeff"
# 研发中心这类部门角色只能含可授予部门的码；iam.user.read 只能给个人
INHERITED = frozenset({"iam.directory.read", "model.read"})


def _unique(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex}"


def _strong_password() -> str:
    return f"Pw-{secrets.token_urlsafe(PASSWORD_ENTROPY_BYTES)}-x!"


def _fresh_ip() -> str:
    """每个客户端一个随机来源 IP：登录限流按 IP 计，用例之间不共用令牌桶。"""
    octets = (secrets.randbelow(OCTET) for _ in range(IP_TAIL_OCTETS))
    return "10." + ".".join(str(o) for o in octets)


@pytest.fixture(scope="module")
def redis_url() -> Iterator[str]:
    env_url = os.environ.get("TEST_REDIS_URL", "").strip()
    if env_url:
        yield env_url
        return
    redis_module = pytest.importorskip("testcontainers.redis")
    container = redis_module.RedisContainer(REDIS_IMAGE)
    container.start()
    try:
        host = container.get_container_host_ip()
        yield f"redis://{host}:{container.get_exposed_port(REDIS_PORT)}/0"
    finally:
        container.stop()


@pytest.fixture(scope="module")
def migrated_url(pg_url: str) -> Iterator[str]:
    """同一 PostgreSQL 容器里另建空库，跑 alembic upgrade head：与生产一样由迁移建表、播种角色。"""
    name = f"iam_e2e_{uuid.uuid4().hex}"
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(pg_url).set(database=name).render_as_string(hide_password=False)
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("DATABASE_URL", url)
            command.upgrade(config, "head")
        yield url
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(scope="module")
def e2e_settings(migrated_url: str, redis_url: str) -> Settings:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="dev",
        database_url=migrated_url,
        redis_url=redis_url,
        encryption_master_key="e" * SECRET_LENGTH,  # type: ignore[arg-type]
        session_secret_key="s" * SECRET_LENGTH,  # type: ignore[arg-type]
        login_max_failures=MAX_FAILURES,
        metrics_enabled=False,
    )
    asyncio.run(_bootstrap_root(settings), loop_factory=asyncio.SelectorEventLoop)
    return settings


async def _bootstrap_root(settings: Settings) -> None:
    """与部署一样：应用启动前先用命令行建出第一个超级管理员。"""
    db = DatabaseManager(settings)
    redis = RedisManager(settings)
    try:
        await cli.execute_account_command(
            cli.CREATE_SUPERADMIN,
            username=ROOT,
            display_name=None,
            session_factory=db.session_factory,
            sessions=RedisSessionStore.from_settings(redis.client, settings),
            min_length=settings.password_min_length,
        )
    finally:
        await redis.aclose()
        await db.dispose()


@asynccontextmanager
async def _running(application: FastAPI) -> AsyncIterator[None]:
    """按 ASGI lifespan 协议启停，与 uvicorn 一样跑完整的 lifespan。"""
    inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
    task = asyncio.create_task(application(scope, inbox.get, outbox.put))
    await inbox.put({"type": "lifespan.startup"})
    started = await outbox.get()
    assert started["type"] == "lifespan.startup.complete", started
    try:
        yield
    finally:
        await inbox.put({"type": "lifespan.shutdown"})
        await outbox.get()
        await task


@pytest.fixture
async def app(e2e_settings: Settings) -> AsyncIterator[FastAPI]:
    application = create_app(settings=e2e_settings)
    async with _running(application):
        yield application


def _client(application: FastAPI, *, csrf: bool = True) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=application, client=(_fresh_ip(), CLIENT_PORT))
    headers = CSRF_HEADER if csrf else {}
    return httpx.AsyncClient(transport=transport, base_url=BASE_URL, headers=headers)


def _code(resp: httpx.Response) -> object:
    return resp.json().get("code")


async def _reset_root(application: FastAPI) -> str:
    _, initial = await cli.execute_account_command(
        cli.RESET_COMMAND,
        username=ROOT,
        display_name=None,
        session_factory=application.state.db.session_factory,
        sessions=application.state.iam_sessions,
        min_length=application.state.settings.password_min_length,
    )
    return initial


async def _login_and_change(user: httpx.AsyncClient, username: str, initial: str) -> str:
    """首次登录必须改密；返回新密码。"""
    resp = await user.post(f"{AUTH}/login", json={"username": username, "password": initial})
    assert resp.status_code == HTTPStatus.OK, resp.text
    assert resp.json()["must_change_password"] is True
    password = _strong_password()
    body = {"current_password": initial, "new_password": password}
    resp = await user.post(f"{AUTH}/password", json=body)
    assert resp.status_code == HTTPStatus.NO_CONTENT, resp.text
    return password


async def _super_admin(application: FastAPI) -> httpx.AsyncClient:
    root = _client(application)
    await _login_and_change(root, ROOT, await _reset_root(application))
    return root


async def _create(root: httpx.AsyncClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
    resp = await root.post(path, json=body)
    assert resp.status_code == HTTPStatus.CREATED, resp.text
    created: dict[str, Any] = resp.json()
    return created


async def _new_member(
    application: FastAPI, root: httpx.AsyncClient, group_ids: list[str] | None = None
) -> tuple[httpx.AsyncClient, str, str]:
    """后台建用户 → 对方首次登录改密；返回（已登录的客户端, 用户 id, 当前密码）。"""
    username = _unique("u")
    body = {"username": username, "display_name": username, "group_ids": group_ids or []}
    created = await _create(root, f"{IAM}/users", body)
    member = _client(application)
    password = await _login_and_change(member, username, created["initial_password"])
    return member, created["user"]["id"], password


@pytest.mark.integration
async def test_first_login_must_change_password_and_cookie_is_strict(app: FastAPI) -> None:
    initial = await _reset_root(app)
    root = _client(app)
    resp = await root.post(f"{AUTH}/login", json={"username": ROOT, "password": initial})
    assert resp.status_code == HTTPStatus.OK, resp.text
    cookie = resp.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    blocked = await root.get(f"{IAM}/users")
    assert blocked.status_code == HTTPStatus.FORBIDDEN
    assert _code(blocked) == "PASSWORD_CHANGE_REQUIRED"
    body = {"current_password": initial, "new_password": _strong_password()}
    assert (await root.post(f"{AUTH}/password", json=body)).status_code == HTTPStatus.NO_CONTENT
    me = (await root.get(f"{AUTH}/me")).json()
    assert me["is_super_admin"] is True
    assert set(me["permissions"]) == set(PERMISSION_CODES)


@pytest.mark.integration
async def test_department_role_is_inherited_by_sub_department_member(app: FastAPI) -> None:
    root = await _super_admin(app)
    parent = await _create(root, f"{IAM}/groups", {"name": _unique("研发")})
    child = await _create(
        root, f"{IAM}/groups", {"name": _unique("平台"), "parent_id": parent["id"]}
    )
    role_body = {"name": _unique("目录"), "permissions": sorted(INHERITED)}
    role = await _create(root, f"{IAM}/roles", role_body)
    binding = {"subject_type": "group", "subject_id": parent["id"]}
    resp = await root.post(f"{IAM}/roles/{role['id']}/bindings", json=binding)
    assert resp.status_code == HTTPStatus.NO_CONTENT, resp.text

    member, member_id, _ = await _new_member(app, root, [child["id"]])
    permissions = set((await member.get(f"{AUTH}/me")).json()["permissions"])
    assert permissions >= INHERITED and "iam.user.read" not in permissions
    found = await member.get(f"{IAM}/directory/search", params={"q": ROOT})
    assert found.status_code == HTTPStatus.OK
    denied = await member.get(f"{IAM}/users")
    assert denied.status_code == HTTPStatus.FORBIDDEN and _code(denied) == "PERMISSION_DENIED"
    audit = (await root.get(AUDIT, params={"action": "authz.denied"})).json()
    assert any(item["actor_id"] == member_id for item in audit["items"])


@pytest.mark.integration
async def test_disabling_a_user_revokes_live_sessions(app: FastAPI) -> None:
    root = await _super_admin(app)
    member, member_id, password = await _new_member(app, root)
    resp = await root.post(f"{IAM}/users/{member_id}/disable")
    assert resp.status_code == HTTPStatus.OK, resp.text
    gone = await member.get(f"{AUTH}/me")
    assert gone.status_code == HTTPStatus.UNAUTHORIZED and _code(gone) == "UNAUTHENTICATED"
    username = resp.json()["username"]
    again = await member.post(f"{AUTH}/login", json={"username": username, "password": password})
    assert again.status_code == HTTPStatus.FORBIDDEN and _code(again) == "ACCOUNT_DISABLED"


@pytest.mark.integration
async def test_lockout_holds_until_an_admin_unlocks(app: FastAPI) -> None:
    root = await _super_admin(app)
    member, member_id, password = await _new_member(app, root)
    username = (await member.get(f"{AUTH}/me")).json()["user"]["username"]
    codes = []
    for _ in range(MAX_FAILURES):
        wrong = {"username": username, "password": _strong_password()}
        codes.append(_code(await member.post(f"{AUTH}/login", json=wrong)))
    # 触发锁定的那一次仍答「账号或密码错误」，之后才提示已锁定（设计第 5 节登录第 5 步）
    assert codes == [INVALID_CREDENTIALS] * MAX_FAILURES
    right = {"username": username, "password": password}
    locked = await member.post(f"{AUTH}/login", json=right)
    assert locked.status_code == HTTPStatus.TOO_MANY_REQUESTS
    assert _code(locked) == "ACCOUNT_LOCKED"
    assert (await root.post(f"{IAM}/users/{member_id}/unlock")).status_code == HTTPStatus.OK
    assert (await member.post(f"{AUTH}/login", json=right)).status_code == HTTPStatus.OK


@pytest.mark.integration
async def test_unsafe_requests_need_custom_header_and_same_origin(app: FastAPI) -> None:
    root = await _super_admin(app)
    bare = _client(app, csrf=False)
    bare.cookies = root.cookies
    body = {"name": _unique("x")}
    resp = await bare.post(f"{IAM}/groups", json=body)
    assert resp.status_code == HTTPStatus.FORBIDDEN and _code(resp) == "CSRF_REJECTED"
    resp = await root.post(f"{IAM}/groups", json=body, headers={"Sec-Fetch-Site": "cross-site"})
    assert resp.status_code == HTTPStatus.FORBIDDEN and _code(resp) == "CSRF_REJECTED"


@pytest.mark.integration
async def test_audit_export_is_excel_friendly_csv_and_is_audited(app: FastAPI) -> None:
    root = await _super_admin(app)
    me = (await root.get(f"{AUTH}/me")).json()
    resp = await root.get(f"{AUDIT}/export", params={"category": "auth"})
    assert resp.status_code == HTTPStatus.OK, resp.text
    assert resp.headers["content-type"].startswith("text/csv")
    assert resp.text.startswith(UTF8_BOM)
    exports = (await root.get(AUDIT, params={"action": "audit.log.export"})).json()
    assert any(item["actor_id"] == me["user"]["id"] for item in exports["items"])
