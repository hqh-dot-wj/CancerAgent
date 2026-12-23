"""全部测试共用的夹具：设置、事件循环，以及 PostgreSQL（tests/support 里是假的外部依赖）。

- pg_url：整个会话一个容器（或环境变量 TEST_DATABASE_URL 指定的库），建好全部表；
- db：每个测试前清空全部表，返回会话工厂；
- api：起好的 store-api，用 api.sign_in(账号) 拿到带登录 Cookie 的客户端。

没有 Docker 时跳过要数据库的测试；CI 里（环境变量 CI）不跳过，直接失败。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from dataclasses import dataclass, field

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.accounts.tables import StoreAccountTable
from app.api import API_PREFIX, CLIENT_HEADER
from app.config import StoreSettings
from app.jobs.context import JobContext
from app.main import create_app
from app.tables import StoreBase
from tests.support.accounts import session_token
from tests.support.fakes import FakeCheckRunner, FakeTxtResolver, MemorySigners
from tests.support.storage import MemoryStorage

# 和 deploy/compose 用同一个镜像
PG_IMAGE = "pgvector/pgvector:1.0.0-pg17"
BASE_URL = f"http://store.test{API_PREFIX}"

# Windows 版 Docker Desktop 上 Ryuk 拿不到端口映射；容器由夹具自己 stop
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")


def pytest_asyncio_loop_factories(
    config: pytest.Config, item: pytest.Item
) -> Mapping[str, Callable[[], asyncio.AbstractEventLoop]]:
    """psycopg 的 async 不支持 Windows 默认的 Proactor 事件循环，统一用 Selector。"""
    _ = (config, item)
    return {"selector": asyncio.SelectorEventLoop}


def make_settings(**overrides: object) -> StoreSettings:
    values: dict[str, object] = {
        "database_url": "postgresql+psycopg://store:store@localhost:5432/store",
        "session_secret_key": "test-secret-value-01-test-secret-value-01",
    }
    return StoreSettings(_env_file=None, **(values | overrides))


def _start_postgres() -> object:
    from testcontainers.community.postgres import PostgresContainer

    container = PostgresContainer(PG_IMAGE, driver="psycopg")
    container.start()
    return container


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    env_url = os.environ.get("TEST_DATABASE_URL", "").strip()
    container = None
    if not env_url:
        try:
            container = _start_postgres()
        except Exception as exc:
            if os.environ.get("CI"):
                raise
            pytest.skip(f"Docker 不可用，跳过要数据库的测试：{exc}")
    url = env_url or container.get_connection_url()
    engine = create_engine(url, poolclass=NullPool)
    try:
        StoreBase.metadata.drop_all(engine)
        StoreBase.metadata.create_all(engine)
        yield url
    finally:
        engine.dispose()
        if container is not None:
            container.stop()


@pytest.fixture
def settings(pg_url: str) -> StoreSettings:
    return make_settings(database_url=pg_url)


@pytest.fixture
async def db(pg_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(pg_url, poolclass=NullPool)
    names = ", ".join(f'"{table.name}"' for table in StoreBase.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
    try:
        yield async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    finally:
        await engine.dispose()


@pytest.fixture
def storage() -> MemoryStorage:
    return MemoryStorage()


@dataclass
class StoreApi:
    """anonymous 是没登录的客户端；sign_in 建一条会话，返回带 Cookie 的客户端。"""

    app: FastAPI
    settings: StoreSettings
    db: async_sessionmaker[AsyncSession]
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    def anonymous(self, **cookies: str) -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, client=("203.0.113.10", 50000)),
            base_url=BASE_URL,
            headers={CLIENT_HEADER: "test"},
            cookies=cookies,
        )
        self.clients.append(client)
        return client

    async def sign_in(self, account: StoreAccountTable) -> httpx.AsyncClient:
        async with self.db() as session, session.begin():
            token = await session_token(session, account, self.settings)
        return self.anonymous(**{self.settings.session_cookie_name: token})


@pytest.fixture
async def api(
    settings: StoreSettings, db: async_sessionmaker[AsyncSession], storage: MemoryStorage
) -> AsyncIterator[StoreApi]:
    app = create_app(settings=settings, storage=storage)
    async with app.router.lifespan_context(app):
        harness = StoreApi(app=app, settings=settings, db=db)
        try:
            yield harness
        finally:
            for client in harness.clients:
                await client.aclose()


@pytest.fixture
def job_context(
    settings: StoreSettings, db: async_sessionmaker[AsyncSession], storage: MemoryStorage
) -> JobContext:
    """直接调任务处理函数用；checker、dns、signers 都是假的，测试里可以改它们的状态。"""
    return JobContext(
        settings=settings,
        session_factory=db,
        storage=storage,
        checker=FakeCheckRunner(),
        dns=FakeTxtResolver(),
        signers=MemorySigners(),
    )
