"""IAM 路由测试的公共装配：只挂被测路由的应用、内存存储、真实会话存储与登录助手。

    async with build_iam_app(users_router, settings=test_settings) as h:
        admin = await h.login_as("admin", permissions={"iam.user.read"})
        resp = await admin.client.get("/api/admin/v1/iam/users")

- 存储 InMemoryIamStore（带默认角色）；审计 MemoryAuditSink；
  会话 RedisSessionStore + FakeAsyncRedis，Cookie 与生产走同一条解析路径（resolve_principal）。
- 默认挂 CSRFMiddleware，客户端默认带 X-Requested-With；
  测 CSRF 拒绝时用 h.client(csrf_header=False)。
- 资源：往 h.resolvers[ResourceType.X] 放 FakeResolver，资源守卫和授权服务就能找到资源。
- 单测不连数据库：请求级会话换成占位对象，谁用到它就当场报错。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import NoReturn

import httpx
from fastapi import APIRouter, FastAPI

from app.core.config import Settings
from app.core.csrf import CSRFMiddleware
from app.core.errors import register_error_handlers
from app.core.redis import TokenBucketLimiter
from app.iam import deps
from app.iam.passwords import hash_password
from app.iam.permissions import SUPER_ADMIN_ROLE_ID, ResourceType, Subject, SubjectType
from app.iam.ports import BindingRecord, NewRole, NewUser, UserRecord
from app.iam.resources import BoundResources, ResourceRef, get_bound_resources
from app.iam.sessions import RedisSessionStore
from tests.conftest import FakeAsyncRedis
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.iam_memory_store import InMemoryIamStore

BASE_URL = "http://testserver"
CSRF_HEADERS = {"X-Requested-With": "fetch"}
TEST_CLIENT_IP = "127.0.0.1"  # httpx.ASGITransport 默认的客户端地址
TEST_USER_AGENT = "pytest"
# 不是合法的 Argon2 哈希：verify_password 恒为 False，这样的账号只能靠 login() 直接建会话
UNUSABLE_PASSWORD_HASH = "!unusable"


class _NoDatabase:
    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(
            f"单测不连数据库（访问了 session.{name}）：请改用 IamStoreDep，或在测试里替换该依赖"
        )


async def _no_database() -> AsyncIterator[_NoDatabase]:
    yield _NoDatabase()


@dataclass(frozen=True)
class RedisManagerStub:
    """生产里 main.py 挂在 app.state.redis 上的 RedisManager，路由用得到的两样：client、limiter。"""

    client: FakeAsyncRedis
    limiter: TokenBucketLimiter


@dataclass
class FakeResolver:
    """ResourceResolver 的内存实现，refs 以资源 id 为键。"""

    refs: dict[str, ResourceRef] = field(default_factory=dict)

    def add(self, ref: ResourceRef) -> ResourceRef:
        self.refs[ref.resource_id] = ref
        return ref

    async def get_resource(self, resource_id: str) -> ResourceRef | None:
        return self.refs.get(resource_id)

    async def transfer_owner(self, resource_id: str, new_owner_id: str) -> None:
        self.refs[resource_id] = replace(self.refs[resource_id], owner_id=new_owner_id)

    async def count_owned(self, owner_id: str) -> int:
        return sum(1 for ref in self.refs.values() if ref.owner_id == owner_id)

    async def transfer_all_owned(self, owner_id: str, new_owner_id: str) -> list[str]:
        owned = [rid for rid, ref in self.refs.items() if ref.owner_id == owner_id]
        for rid in owned:
            self.refs[rid] = replace(self.refs[rid], owner_id=new_owner_id)
        return owned


@dataclass(frozen=True)
class LoggedIn:
    """已登录的测试用户：client 带着他的会话 Cookie。"""

    user: UserRecord
    client: httpx.AsyncClient
    token: str
    session_id: str


@dataclass
class IamTestApp:
    app: FastAPI
    settings: Settings
    store: InMemoryIamStore
    audit: MemoryAuditSink
    redis: FakeAsyncRedis
    sessions: RedisSessionStore
    resolvers: dict[ResourceType, FakeResolver] = field(default_factory=dict)
    _clients: list[httpx.AsyncClient] = field(default_factory=list)

    @property
    def cookie_name(self) -> str:
        return self.settings.resolved_session_cookie_name()

    def client(self, *, csrf_header: bool = True, token: str | None = None) -> httpx.AsyncClient:
        """新客户端；token 给出时带上会话 Cookie。退出 build_iam_app 时统一关闭。"""
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url=BASE_URL,
            headers=CSRF_HEADERS if csrf_header else {},
        )
        if token is not None:
            client.cookies.set(self.cookie_name, token)
        self._clients.append(client)
        return client

    def resolver(self, resource_type: ResourceType) -> FakeResolver:
        """取（没有就建）某类资源的假解析器。"""
        return self.resolvers.setdefault(resource_type, FakeResolver())

    async def create_user(
        self,
        username: str,
        *,
        permissions: Iterable[str] = (),
        super_admin: bool = False,
        group_ids: Iterable[str] = (),
        password: str | None = None,
        must_change_password: bool = False,
        display_name: str | None = None,
    ) -> UserRecord:
        """建一个启用中的用户；permissions 非空时为他单独建一个角色并绑定。"""
        password_hash = (
            UNUSABLE_PASSWORD_HASH if password is None else await hash_password(password)
        )
        user = await self.store.create_user(
            NewUser(
                username=username,
                display_name=display_name or username,
                password_hash=password_hash,
                must_change_password=must_change_password,
            )
        )
        codes = frozenset(permissions)
        if codes:
            role = await self.store.create_role(
                NewRole(name=f"测试角色-{username}", description="", permissions=codes)
            )
            await self.store.add_role_binding(_user_binding(role.id, user.id))
        if super_admin:
            await self.store.add_role_binding(_user_binding(SUPER_ADMIN_ROLE_ID, user.id))
        groups = list(group_ids)
        if groups:
            await self.store.set_user_groups(user.id, groups)
        return user

    async def login(self, user: UserRecord, *, csrf_header: bool = True) -> LoggedIn:
        """为已有用户直接建会话（不走登录接口），返回带 Cookie 的客户端。"""
        token, record = await self.sessions.create_session(
            user.id, ip=TEST_CLIENT_IP, user_agent=TEST_USER_AGENT
        )
        client = self.client(csrf_header=csrf_header, token=token)
        return LoggedIn(user=user, client=client, token=token, session_id=record.session_id)

    async def login_as(
        self,
        username: str = "actor",
        *,
        permissions: Iterable[str] = (),
        super_admin: bool = False,
        group_ids: Iterable[str] = (),
        must_change_password: bool = False,
    ) -> LoggedIn:
        user = await self.create_user(
            username,
            permissions=permissions,
            super_admin=super_admin,
            group_ids=group_ids,
            must_change_password=must_change_password,
        )
        return await self.login(user)

    async def aclose(self) -> None:
        clients, self._clients = self._clients, []
        await asyncio.gather(*(client.aclose() for client in clients))


def _user_binding(role_id: str, user_id: str) -> BindingRecord:
    return BindingRecord(
        role_id=role_id,
        subject=Subject(SubjectType.USER, user_id),
        granted_by=None,
        granted_at=datetime.now(UTC),
    )


def attach_iam_test_state(
    app: FastAPI, *, settings: Settings, store: InMemoryIamStore | None = None
) -> IamTestApp:
    """把 IAM 依赖换成内存实现，挂到已有应用上（如 create_app() 造出的完整应用）。

    不跑 lifespan 时 app.state 上没有数据库和 Redis，这里补上 IAM 用到的那几样。
    调用方负责最后 await harness.aclose()。
    """
    redis = FakeAsyncRedis()
    harness = IamTestApp(
        app=app,
        settings=settings,
        store=store or InMemoryIamStore(),
        audit=MemoryAuditSink(),
        redis=redis,
        sessions=RedisSessionStore.from_settings(redis, settings),
    )
    app.state.settings = settings
    app.state.iam_sessions = harness.sessions
    app.state.redis = RedisManagerStub(client=redis, limiter=TokenBucketLimiter(redis))
    app.dependency_overrides[deps.open_request_session] = _no_database
    app.dependency_overrides[deps.get_iam_store] = lambda: harness.store
    app.dependency_overrides[deps.get_audit_sink] = lambda: harness.audit
    app.dependency_overrides[get_bound_resources] = lambda: BoundResources(harness.resolvers)
    return harness


@asynccontextmanager
async def build_iam_app(
    *routers: APIRouter,
    settings: Settings,
    csrf: bool = True,
    store: InMemoryIamStore | None = None,
) -> AsyncIterator[IamTestApp]:
    """只挂给定路由的应用；生产里 main.py 做的装配在这里用内存实现代替。"""
    app = FastAPI()
    register_error_handlers(app)
    for router in routers:
        app.include_router(router)
    if csrf:
        app.add_middleware(CSRFMiddleware, allowed_origins=settings.cors_origin_list())
    harness = attach_iam_test_state(app, settings=settings, store=store)
    try:
        yield harness
    finally:
        await harness.aclose()
