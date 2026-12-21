"""六边形架构（Ports & Adapters）纯领域存储端口与计量流水契约（对 SQLAlchemy 零依赖）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from app.model_hub.domain.enums import CredentialStatus, ModelCategory
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    EmbeddingSpaceSnapshot,
    EndpointSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)


@dataclass(frozen=True, slots=True)
class UsageLogRecord:
    """单次模型网关调用计量与路由决策流水（纯领域对象，由外层仓储负责落表）。"""

    provider_id: str
    model_id: str
    credential_id: str | None
    category: str
    agent_id: str | None = None
    agent_version_id: str | None = None
    user_id: str | None = None
    department_id: str | None = None
    conversation_id: str | None = None
    run_id: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_input_tokens: int = 0
    estimated_usage: bool = False
    billing_unit: str = "tokens"
    unit_quantity: float = 0.0
    usage_metrics: dict[str, float] = field(default_factory=dict)
    cost_cny: float = 0.0
    ttft_ms: float | None = None
    latency_ms: float = 0.0
    transition: str = "direct"
    transition_reason: str | None = None
    status: str = "ok"
    error_code: str | None = None
    # 非空时同一个键只记一次：作业轮询到终态后进程崩溃、拿旧句柄再轮询，不会重复计费
    idempotency_key: str | None = None


class ModelCatalogStore(Protocol):
    """供网关与路由器读取配置快照、回写凭证冷却及记录计量的只读/状态端口。"""

    async def get_model(self, model_id: str) -> ModelSnapshot | None: ...
    async def get_models_by_ids(self, model_ids: Sequence[str]) -> dict[str, ModelSnapshot]: ...
    async def list_models_by_name(
        self,
        model_name: str,
        category: ModelCategory,
    ) -> list[ModelSnapshot]: ...
    async def get_provider(self, provider_id: str) -> ProviderSnapshot | None: ...
    async def get_providers_by_ids(
        self, provider_ids: Sequence[str]
    ) -> dict[str, ProviderSnapshot]: ...
    async def get_route_by_alias(self, alias: str) -> RouteGroupSnapshot | None: ...
    async def get_embedding_space(self, space_id: int) -> EmbeddingSpaceSnapshot | None: ...
    async def mark_credential_cooldown(
        self,
        credential_id: str,
        *,
        status: CredentialStatus,
        cooldown_until: datetime | None,
        error_message: str,
    ) -> None: ...
    async def record_usage(self, entry: UsageLogRecord) -> None: ...


class ModelHubAdminStore(ModelCatalogStore, Protocol):
    """供 ModelHubService 管理面调用的持久化端口（完全以领域快照交互，屏蔽 ORM 细节）。"""

    async def create_provider(self, provider: ProviderSnapshot) -> ProviderSnapshot: ...
    async def list_providers(self) -> list[ProviderSnapshot]: ...
    async def add_credential(self, credential: CredentialSnapshot) -> CredentialSnapshot: ...
    async def add_endpoint(self, endpoint: EndpointSnapshot) -> EndpointSnapshot: ...
    async def create_model(self, model: ModelSnapshot) -> ModelSnapshot: ...
    async def list_models(self, *, category: str | None = None) -> list[ModelSnapshot]: ...
    async def create_embedding_space(
        self,
        *,
        name: str,
        model_id: str,
        model_version: str,
        dims: int,
        input_format: str,
        vector_type: str,
    ) -> EmbeddingSpaceSnapshot: ...
    async def list_embedding_spaces(self) -> list[EmbeddingSpaceSnapshot]: ...
    async def create_route(
        self,
        route: RouteGroupSnapshot,
        *,
        description: str | None = None,
    ) -> RouteGroupSnapshot: ...
    async def list_routes(self) -> list[RouteGroupSnapshot]: ...
