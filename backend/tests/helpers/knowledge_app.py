"""知识库路由测试的应用：SQL 版 IAM 存储 + 真实知识库资源解析器 + 替身（模型中心、对象存储、队列）。

用法（集成测试，夹具来自 tests/integration/conftest.py）：

    @pytest.fixture
    async def kapp(pg_session_factory, test_settings):
        harness = build_knowledge_app(documents.router, pg_session_factory, settings=test_settings)
        try:
            yield harness
        finally:
            await harness.aclose()

    owner = await create_user(kapp.factory, "owner", permissions={"knowledge.create"})
    client = await kapp.login(owner)

传入的是 app/knowledge/api 下某个子路由时，按生产的前缀挂载；传汇总路由时把 prefix 设为 ""。
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
from fastapi import APIRouter, FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import BindingRecord, GrantRecord, NewRole, NewUser, UserRecord
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRegistry
from app.iam.sessions import RedisSessionStore
from app.knowledge.deps import (
    get_model_hub_port,
    get_object_storage,
    get_task_queue,
    get_web_fetcher,
)
from app.knowledge.resources import register_knowledge_resources
from app.knowledge.router import KNOWLEDGE_API_PREFIX
from tests.conftest import FakeAsyncRedis
from tests.helpers.knowledge_fakes import (
    FakeModelHub,
    FakeObjectStorage,
    FakeWebFetcher,
    RecordingTaskQueue,
)


@dataclass
class KnowledgeTestApp:
    app: FastAPI
    factory: async_sessionmaker[AsyncSession]
    settings: Settings
    sessions: RedisSessionStore
    model_hub: FakeModelHub
    storage: FakeObjectStorage
    queue: RecordingTaskQueue
    web_fetcher: FakeWebFetcher = field(default_factory=FakeWebFetcher)
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    async def login(self, user: UserRecord) -> httpx.AsyncClient:
        token, _ = await self.sessions.create_session(user.id, ip=None, user_agent=None)
        # 接线或依赖里的异常以 500 响应出现（请求事务照常回滚），而不是在测试里直接抛出
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        client = httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers={"X-Requested-With": "fetch"},
        )
        client.cookies.set(self.settings.resolved_session_cookie_name(), token)
        self.clients.append(client)
        return client

    async def aclose(self) -> None:
        await asyncio.gather(*(client.aclose() for client in self.clients))
        self.clients.clear()


def build_knowledge_app(
    router: APIRouter,
    pg_session_factory: async_sessionmaker[AsyncSession],
    *,
    settings: Settings,
    prefix: str = KNOWLEDGE_API_PREFIX,
    model_hub: FakeModelHub | None = None,
    storage: FakeObjectStorage | None = None,
    queue: RecordingTaskQueue | None = None,
) -> KnowledgeTestApp:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router, prefix=prefix)
    registry = ResourceRegistry()
    register_knowledge_resources(registry)
    sessions = RedisSessionStore.from_settings(FakeAsyncRedis(), settings)
    app.state.settings = settings
    app.state.db = SimpleNamespace(session_factory=pg_session_factory)
    app.state.iam_store_factory = SqlAlchemyIamStore
    app.state.iam_sessions = sessions
    app.state.iam_resources = registry
    harness = KnowledgeTestApp(
        app=app,
        factory=pg_session_factory,
        settings=settings,
        sessions=sessions,
        model_hub=model_hub or FakeModelHub(),
        storage=storage or FakeObjectStorage(),
        queue=queue or RecordingTaskQueue(),
    )
    app.dependency_overrides[get_model_hub_port] = lambda: harness.model_hub
    app.dependency_overrides[get_object_storage] = lambda: harness.storage
    app.dependency_overrides[get_task_queue] = lambda: harness.queue
    app.dependency_overrides[get_web_fetcher] = lambda: harness.web_fetcher
    return harness


async def create_user(
    factory: async_sessionmaker[AsyncSession],
    username: str,
    *,
    permissions: Collection[str] = (),
) -> UserRecord:
    """已改过初始密码的账号；给了 permissions 时建一个只含这些权限码的角色并绑给他。"""
    async with factory() as session:
        store = SqlAlchemyIamStore(session)
        user = await store.create_user(
            NewUser(
                username=username,
                display_name=username,
                password_hash="!unusable",
                must_change_password=False,
            )
        )
        if permissions:
            role = await store.create_role(
                NewRole(
                    name=f"测试角色{username}",
                    description="",
                    permissions=frozenset(permissions),
                )
            )
            await store.add_role_binding(
                BindingRecord(
                    role_id=role.id,
                    subject=Subject(SubjectType.USER, user.id),
                    granted_by=None,
                    granted_at=datetime.now(UTC),
                )
            )
        await session.commit()
    return user


async def grant_kb(
    factory: async_sessionmaker[AsyncSession],
    kb_id: str,
    user: UserRecord,
    level: Level,
) -> None:
    """直接写授权行（不经过授权接口）。"""
    async with factory() as session:
        await SqlAlchemyIamStore(session).upsert_resource_grant(
            GrantRecord(
                resource_type=ResourceType.KNOWLEDGE_BASE,
                resource_id=kb_id,
                subject=Subject(SubjectType.USER, user.id),
                level=level,
                granted_by=None,
                granted_at=datetime.now(UTC),
            )
        )
        await session.commit()
