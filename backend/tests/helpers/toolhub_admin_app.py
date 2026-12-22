"""工具中心后台接口的单测应用（不连数据库，docs/design/toolhub-v1.md 第 9.2 节）。

只挂 toolhub 的路由；IAM 用内存实现（attach_iam_test_state），仓储换成 toolhub_admin_memory 的
内存实现，另外补上 main.py 装配的几样：
- app.state.cipher：真的信封加密器，测试可以解开密文核对明文；
- app.state.toolhub_references：登记了 FakeReferences，测试往里放线上版本的引用；
- app.state.toolhub_service：RecordingToolhub，记下目标检查的参数；
- app.state.redis.idempotency：内存 Redis 上的幂等存储。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.crypto import EnvelopeCipher
from app.core.errors import register_error_handlers
from app.core.idempotency import IdempotencyStore
from app.core.utils import utcnow
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord, UserRecord
from app.iam.resources import ResourceRef
from app.toolhub.admin.context import admin_stores
from app.toolhub.execution.secrets import SecretColumn, decrypt_secret
from app.toolhub.references import ToolhubReference, ToolhubReferenceRegistry
from app.toolhub.router import TOOLHUB_API_PREFIX, router
from app.toolhub.tables import InstalledToolTable
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.iam_app import IamTestApp, attach_iam_test_state
from tests.helpers.toolhub_admin_memory import MemoryAdminStores, ToolhubMemory
from tests.helpers.toolhub_fakes import FakeToolhub

API = TOOLHUB_API_PREFIX
CIPHER = EnvelopeCipher(active_version=1, key_ring={1: "toolhub-admin-unit-master-key-0123"})


@dataclass
class FakeReferences:
    """引用源（ToolhubReferenceSource）的替身：返回 target_id 在查询里的那些引用。"""

    items: list[ToolhubReference] = field(default_factory=list)
    queries: list[tuple[tuple[str, ...], tuple[str, ...]]] = field(default_factory=list)

    async def find_references(
        self,
        session: AsyncSession,
        *,
        binding_ids: Sequence[str] = (),
        credential_ids: Sequence[str] = (),
    ) -> list[ToolhubReference]:
        self.queries.append((tuple(binding_ids), tuple(credential_ids)))
        wanted = set(binding_ids) | set(credential_ids)
        return [item for item in self.items if item.target_id in wanted]

    async def agent_names(self, session: AsyncSession, agent_ids: Sequence[str]) -> dict[str, str]:
        return {}


def reference(
    target_id: str,
    agent_id: uuid.UUID,
    *,
    kind: str = "binding",
    operations: tuple[str, ...] | None = None,
) -> ToolhubReference:
    """一条线上版本的引用；operations 为 None 表示智能体节点整体使用。"""
    return ToolhubReference(
        kind="binding" if kind == "binding" else "http_credential",
        target_id=target_id,
        agent_id=str(agent_id),
        agent_name="线上智能体",
        agent_version_id=str(uuid.uuid4()),
        version=1,
        operations=operations,
    )


@dataclass
class RecordingToolhub(FakeToolhub):
    """FakeToolhub 加上记录 check_http_target 的参数。"""

    target_checks: list[tuple[str, str | None, str | None]] = field(default_factory=list)

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        self.target_checks.append((url, agent_id, credential_id))
        return self.http_target_code


@dataclass
class ToolhubAdminApp:
    app: FastAPI
    iam: IamTestApp
    memory: ToolhubMemory
    references: FakeReferences
    toolhub: RecordingToolhub

    @property
    def audit(self) -> MemoryAuditSink:
        return self.iam.audit

    def add_agent(self, owner: UserRecord, name: str = "客服助手") -> uuid.UUID:
        """owner 是所有者：智能体上的动作他都有。"""
        agent_id = uuid.uuid4()
        ref = ResourceRef(ResourceType.AGENT, str(agent_id), owner.id, name)
        self.iam.resolver(ResourceType.AGENT).add(ref)
        return agent_id

    async def grant_agent(self, user: UserRecord, agent_id: uuid.UUID, level: Level) -> None:
        await self._grant(ResourceType.AGENT, str(agent_id), user, level)

    async def grant_tool_use(self, user: UserRecord, tool: InstalledToolTable) -> None:
        await self._grant(ResourceType.TOOL, tool.id, user, Level.USE)

    async def _grant(
        self, resource_type: ResourceType, resource_id: str, user: UserRecord, level: Level
    ) -> None:
        await self.iam.store.upsert_resource_grant(
            GrantRecord(
                resource_type=resource_type,
                resource_id=resource_id,
                subject=Subject(SubjectType.USER, user.id),
                level=level,
                granted_by=None,
                granted_at=utcnow(),
            )
        )

    def binding_secret(self, binding_id: str) -> str | None:
        """解开绑定自带凭据的密文（AAD 是 tool_binding_secret:{id}）。"""
        token = self.memory.bindings[binding_id].secret_enc
        if token is None:
            return None
        return decrypt_secret(CIPHER, SecretColumn.BINDING_CREDENTIAL, binding_id, token)

    def credential_secret(self, credential_id: str) -> str:
        token = self.memory.credentials[credential_id].secret_enc
        return decrypt_secret(CIPHER, SecretColumn.HTTP_CREDENTIAL, credential_id, token)

    def actions(self) -> list[str]:
        return self.audit.actions()


@asynccontextmanager
async def build_toolhub_admin_app(settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    iam = attach_iam_test_state(app, settings=settings)
    memory = ToolhubMemory()
    references = FakeReferences()
    registry = ToolhubReferenceRegistry()
    registry.register(references)
    toolhub = RecordingToolhub()
    app.state.cipher = CIPHER
    app.state.toolhub_references = registry
    app.state.toolhub_service = toolhub
    stub = app.state.redis
    app.state.redis = SimpleNamespace(
        client=stub.client, limiter=stub.limiter, idempotency=IdempotencyStore(stub.client)
    )
    app.dependency_overrides[admin_stores] = lambda: MemoryAdminStores(memory)
    harness = ToolhubAdminApp(
        app=app, iam=iam, memory=memory, references=references, toolhub=toolhub
    )
    try:
        yield harness
    finally:
        await iam.aclose()
