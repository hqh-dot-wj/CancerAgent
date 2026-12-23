"""集成测试公共夹具：真实 PostgreSQL。

来源优先级：环境变量 TEST_DATABASE_URL（psycopg 异步连接串）→ testcontainers 拉起 pgvector 容器。
两者都不可用时跳过，不阻塞纯单测环境。

- pg_url：整个测试会话共用一个容器。
- pg_engine：每个测试按 ORM 元数据重建全部表（不跑迁移；迁移本身由迁移测试单独验证）。
- pg_session：每个测试一个会话，结束时回滚。
"""

from __future__ import annotations

import asyncio
import importlib
import os
from collections.abc import AsyncIterator, Callable, Iterator, Mapping

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import app.iam.tables  # noqa: F401  确保 IAM 表注册进元数据
from app.core.database import Base

# 钉住版本：HNSW 迭代扫描等行为随 pgvector 版本变化，和 deploy/compose 用同一个镜像
PG_IMAGE = "pgvector/pgvector:1.0.0-pg17"
# 导入即把表注册进 ORM 元数据，create_all 才会建这些表
importlib.import_module("app.knowledge.tables")
# run 指向 agent、agent_version 的外键是字符串写的：两边的表都要注册，否则建表时找不到被引用的表
importlib.import_module("app.agent.tables")
importlib.import_module("app.runtime.tables")
importlib.import_module("app.toolhub.package_tables")
importlib.import_module("app.toolhub.skill_tables")
importlib.import_module("app.toolhub.store_tables")

# Windows 版 Docker Desktop 上 Ryuk 清理容器拿不到 8080 端口映射；容器由夹具自己 stop。
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")


def pytest_asyncio_loop_factories(
    config: pytest.Config, item: pytest.Item
) -> Mapping[str, Callable[[], asyncio.AbstractEventLoop]]:
    """psycopg 异步模式不支持 Windows 默认的 Proactor 事件循环，集成测试统一用 Selector。"""
    _ = (config, item)
    return {"selector": asyncio.SelectorEventLoop}


def _to_async_url(url: str) -> str:
    for prefix in ("postgresql+psycopg2://", "postgresql://"):
        if url.startswith(prefix):
            return url.replace(prefix, "postgresql+psycopg://", 1)
    return url


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    env_url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if env_url:
        yield env_url
        return
    try:
        from testcontainers.community.postgres import PostgresContainer
    except ImportError:
        pytest.skip("未安装 testcontainers 且未配置 TEST_DATABASE_URL")
    container = PostgresContainer(PG_IMAGE)
    try:
        container.start()
    except Exception as exc:
        pytest.skip(f"Docker / PostgreSQL 容器不可用，跳过集成测试: {exc}")
    try:
        yield _to_async_url(container.get_connection_url())
    finally:
        container.stop()


@pytest.fixture
async def pg_engine(pg_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(pg_url, echo=False)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS btree_gin"))
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def pg_session_factory(pg_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(bind=pg_engine, expire_on_commit=False, autoflush=False)


@pytest.fixture
async def pg_session(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with pg_session_factory() as session:
        try:
            yield session
        finally:
            await session.rollback()
