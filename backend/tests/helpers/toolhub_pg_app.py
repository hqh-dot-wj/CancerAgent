"""连真数据库的工具中心后台应用（集成测试共用）。

只挂 toolhub 的路由：IAM 用 SQL 存储，会话在 FakeAsyncRedis 上；线上版本的引用登记一个
FakeReferences，测试往里放；ToolhubService 是 RecordingToolhub，记下目标检查的参数。
"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.resources import register_agent_resources
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.core.idempotency import IdempotencyStore
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRegistry
from app.iam.sessions import RedisSessionStore
from app.toolhub.references import ToolhubReferenceRegistry
from app.toolhub.resources import register_toolhub_resources
from app.toolhub.router import router as toolhub_router
from tests.conftest import FakeAsyncRedis
from tests.helpers.agent_app import AgentTestApp
from tests.helpers.toolhub_admin_app import CIPHER, FakeReferences, RecordingToolhub

__all__ = ["build_toolhub_pg_app"]


def build_toolhub_pg_app(
    factory: async_sessionmaker[AsyncSession], settings: Settings
) -> tuple[AgentTestApp, FakeReferences]:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(toolhub_router)
    registry = ResourceRegistry()
    register_agent_resources(registry)
    register_toolhub_resources(registry)
    redis = FakeAsyncRedis()
    sessions = RedisSessionStore.from_settings(redis, settings)
    references = FakeReferences()
    reference_registry = ToolhubReferenceRegistry()
    reference_registry.register(references)
    app.state.settings = settings
    app.state.db = SimpleNamespace(session_factory=factory)
    app.state.iam_store_factory = SqlAlchemyIamStore
    app.state.iam_sessions = sessions
    app.state.iam_resources = registry
    app.state.redis = SimpleNamespace(client=redis, idempotency=IdempotencyStore(redis))
    app.state.cipher = CIPHER
    app.state.toolhub_references = reference_registry
    app.state.toolhub_service = RecordingToolhub()
    harness = AgentTestApp(
        app=app, factory=factory, settings=settings, sessions=sessions, redis=redis
    )
    return harness, references
