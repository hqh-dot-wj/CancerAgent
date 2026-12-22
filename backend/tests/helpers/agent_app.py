"""智能体测试的公共件（A2）：路由测试应用、模型描述的替身、能发布的图、直接写授权行。

路由测试应用：SQL 版 IAM 存储 + 真实的智能体、知识库资源解析器；模型和路由的描述
（model_hub.targets.describe_targets）换成 FakeTargets，按目标原文登记。

用法（集成测试，夹具来自 tests/integration/conftest.py）：

    @pytest.fixture
    async def harness(pg_session_factory, test_settings, monkeypatch):
        app = build_agent_app(pg_session_factory, settings=test_settings)
        app.targets = install_fake_targets(monkeypatch)
        try:
            yield app
        finally:
            await app.aclose()

    owner = await create_user(harness.factory, "owner", permissions={"agent.create"})
    client = await harness.login(owner)
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dsl import Graph, SnapshotResources, default_graph
from app.agent.enums import AgentKind
from app.agent.resources import register_agent_resources
from app.agent.router import AGENT_API_PREFIX, router
from app.agent.validation import Issue
from app.agent.validation import resources as resource_check
from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.core.idempotency import IdempotencyStore
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord, UserRecord
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRegistry
from app.iam.sessions import RedisSessionStore
from app.knowledge.resources import register_knowledge_resources
from app.model_hub.domain import ModelCapability, ModelCategory
from app.model_hub.targets import TargetDescription
from tests.conftest import FakeAsyncRedis

AGENTS_URL = AGENT_API_PREFIX
CHAT_MODEL = "mdl_chat"
RERANK_MODEL = "mdl_rerank"
ROUTE_PREFIX = "@"
# 智能体节点自带检索时，发布要求填好没命中时的回复
NO_HIT_REPLY = {"mode": "fixed_reply", "text": "没有找到相关资料"}


@dataclass
class FakeTargets:
    """describe_targets 的替身：键是目标原文；calls 记下每次批量查了哪些目标。"""

    items: dict[str, TargetDescription] = field(default_factory=dict)
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def add(
        self,
        target: str,
        *,
        resource_id: str | None = None,
        category: ModelCategory = ModelCategory.LLM,
        enabled: bool = True,
        capabilities: Iterable[ModelCapability] = (),
    ) -> TargetDescription:
        """resource_id 不传时：模型用模型 id，路由用 mrt_ 加别名。"""
        is_route = target.startswith(ROUTE_PREFIX)
        default_id = f"mrt_{target.removeprefix(ROUTE_PREFIX)}" if is_route else target
        item = TargetDescription(
            target=target,
            kind="route" if is_route else "model",
            resource_id=resource_id or default_id,
            name=target,
            category=category,
            enabled=enabled,
            capabilities=frozenset(capabilities),
        )
        self.items[target] = item
        return item

    async def __call__(
        self, session: AsyncSession, targets: Collection[str]
    ) -> dict[str, TargetDescription]:
        wanted = tuple(dict.fromkeys(target for target in targets if target))
        self.calls.append(wanted)
        return {target: self.items[target] for target in wanted if target in self.items}


class StaticChecker:
    """ResourceChecker 的替身：check 返回给定的问题，snapshot_resources 返回给定的清单。"""

    def __init__(
        self, issues: list[Issue] | None = None, resources: SnapshotResources | None = None
    ) -> None:
        self.issues = issues or []
        self.resources = resources or SnapshotResources()
        self.checked: list[bool] = []
        self.listed = 0

    async def check(self, graph: Graph, *, kind: AgentKind, with_permissions: bool) -> list[Issue]:
        self.checked.append(with_permissions)
        return list(self.issues)

    async def snapshot_resources(self, graph: Graph) -> SnapshotResources:
        self.listed += 1
        return self.resources


def install_fake_targets(monkeypatch: pytest.MonkeyPatch) -> FakeTargets:
    fake = FakeTargets()
    monkeypatch.setattr(resource_check, "describe_targets", fake)
    return fake


def graph_with_model(
    kind: AgentKind = AgentKind.CHAT, model: str = CHAT_MODEL, **agent_config: Any
) -> Graph:
    """默认草稿把智能体节点的模型选上，结构和引用都没有问题；agent_config 覆盖节点的其他配置。"""
    data = default_graph(kind).model_dump(mode="json")
    for node in data["nodes"]:
        if node["type"] == "agent":
            node["config"]["model"]["model_or_route"] = model
            node["config"].update(agent_config)
    return Graph.model_validate(data)


def agent_knowledge(kb_ids: list[str], **options: Any) -> dict[str, Any]:
    """智能体节点的 knowledge 配置，结构校验能过；options 是检索参数（RetrievalOptions）。"""
    return {"kb_ids": kb_ids, "options": options, "no_hit_policy": NO_HIT_REPLY}


def user_subject(user: UserRecord) -> Subject:
    return Subject(SubjectType.USER, user.id)


async def grant(
    factory: async_sessionmaker[AsyncSession],
    resource_type: ResourceType,
    resource_id: str,
    subject: Subject,
    level: Level,
) -> None:
    """直接写授权行（不经过授权接口）。"""
    async with factory() as session:
        await SqlAlchemyIamStore(session).upsert_resource_grant(
            GrantRecord(
                resource_type=resource_type,
                resource_id=resource_id,
                subject=subject,
                level=level,
                granted_by=None,
                granted_at=datetime.now(UTC),
            )
        )
        await session.commit()


async def revoke(
    factory: async_sessionmaker[AsyncSession],
    resource_type: ResourceType,
    resource_id: str,
) -> None:
    """删掉这个资源上的全部授权行。"""
    async with factory() as session:
        await SqlAlchemyIamStore(session).delete_resource_grants(resource_type, resource_id)
        await session.commit()


@dataclass(frozen=True)
class AuditRow:
    action: str
    outcome: str
    error_code: str | None
    summary: dict[str, Any]


async def audit_rows(factory: async_sessionmaker[AsyncSession], resource_id: str) -> list[AuditRow]:
    """这个智能体上的审计，按时间先后。"""
    table = AuditLogTable
    stmt = (
        select(table.action, table.outcome, table.error_code, table.summary)
        .where(table.resource_type == ResourceType.AGENT.value, table.resource_id == resource_id)
        .order_by(table.at, table.id)
    )
    async with factory() as session:
        rows = (await session.execute(stmt)).all()
    return [AuditRow(row.action, row.outcome, row.error_code, row.summary) for row in rows]


@dataclass
class AgentTestApp:
    app: FastAPI
    factory: async_sessionmaker[AsyncSession]
    settings: Settings
    sessions: RedisSessionStore
    redis: FakeAsyncRedis
    targets: FakeTargets = field(default_factory=FakeTargets)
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


def build_agent_app(
    pg_session_factory: async_sessionmaker[AsyncSession], *, settings: Settings
) -> AgentTestApp:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    registry = ResourceRegistry()
    register_agent_resources(registry)
    register_knowledge_resources(registry)
    redis = FakeAsyncRedis()
    sessions = RedisSessionStore.from_settings(redis, settings)
    app.state.settings = settings
    app.state.db = SimpleNamespace(session_factory=pg_session_factory)
    app.state.iam_store_factory = SqlAlchemyIamStore
    app.state.iam_sessions = sessions
    app.state.iam_resources = registry
    # 生产里是 RedisManager：拒绝审计的限流用 client，新建智能体的幂等用 idempotency
    app.state.redis = SimpleNamespace(client=redis, idempotency=IdempotencyStore(redis))
    return AgentTestApp(
        app=app, factory=pg_session_factory, settings=settings, sessions=sessions, redis=redis
    )
