"""六边形架构（Ports & Adapters）纯领域存储端口与计量流水契约（对 SQLAlchemy 零依赖）。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from app.model_hub.domain.enums import CredentialStatus, ModelCategory, ResourceStatus
from app.model_hub.domain.references import ExternalReference, ReferenceQuery
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    EmbeddingSpaceSnapshot,
    EndpointSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.domain.usage import (
    UsageGranularity,
    UsageGroupBy,
    UsageGroupsData,
    UsageQuery,
    UsageRecordPage,
    UsageTotalsData,
    UsageTrendPointData,
)


@dataclass(frozen=True, slots=True)
class UsageLogRecord:
    """单次模型网关调用计量与路由决策流水（纯领域对象，由外层仓储负责落表）。

    字段名与 model_usage_log 的列名一一对应（仓储用 asdict 落表）。provider_id、model_id 为空：
    失败发生在选出候选之前（路由不存在、驻留不满足），只记 requested_target 和错误码。
    """

    provider_id: str | None
    model_id: str | None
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
    # 归属与请求目标（docs/design/model-hub-v2.md 第 3 节），来自 AttributionContext 与调用方的目标
    kb_id: str | None = None
    document_id: str | None = None
    purpose: str | None = None
    requested_target: str | None = None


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
    async def reset_credential_status(self, credential_id: str) -> None:
        """调用成功后复位：回到 enabled、失败计数清零、去掉冷却；管理员停用的不动。独立事务。"""
        ...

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


# --- v2：管理闭环与用量查询（docs/design/model-hub-v2.md 第 5、6 节） ---


@dataclass(frozen=True, slots=True)
class CredentialHealth:
    """凭据行上快照里没有的健康字段，管理面展示用。"""

    consecutive_failures: int = 0
    last_error: str | None = None


@dataclass(frozen=True, slots=True)
class EndpointHealth:
    """自建节点最近一次健康检查的结果。"""

    last_latency_ms: float | None = None
    last_checked_at: datetime | None = None
    last_error: str | None = None


@dataclass(frozen=True, slots=True)
class RowMeta:
    """模型、路由行上快照里没有的展示字段。"""

    description: str | None = None
    updated_at: datetime | None = None


class CatalogInvalidator(Protocol):
    """目录快照缓存的失效入口（CatalogSnapshotCache 满足它）。

    scope 取 providers、models、spaces、routes；manage_repo 和 repo 同层、不能互相 import，
    所以经由这个端口拿缓存。
    """

    async def invalidate(self, scope: str = "all") -> None: ...


class ModelHubManageStore(Protocol):
    """管理面的修改、启停、删除与引用查询端口（manage_repo.py 实现）。

    changes 是「列名 → 新值」，只含调用方显式传了的字段；找不到行时返回 None 或 False。
    写完由实现负责让目录快照缓存失效。
    """

    async def load_credential_health(
        self, credential_ids: Sequence[str]
    ) -> dict[str, CredentialHealth]: ...
    async def load_endpoint_health(
        self, endpoint_ids: Sequence[str]
    ) -> dict[str, EndpointHealth]: ...
    async def load_model_meta(self, model_ids: Sequence[str]) -> dict[str, RowMeta]: ...
    async def load_route_meta(self, route_ids: Sequence[str]) -> dict[str, RowMeta]: ...
    async def load_route(self, route_id: str) -> RouteGroupSnapshot | None: ...

    async def update_provider(
        self, provider_id: str, changes: Mapping[str, Any]
    ) -> ProviderSnapshot | None: ...
    async def set_provider_status(
        self, provider_id: str, status: ResourceStatus
    ) -> ProviderSnapshot | None: ...
    async def delete_provider(self, provider_id: str) -> bool: ...

    async def update_credential(
        self, credential_id: str, changes: Mapping[str, Any]
    ) -> CredentialSnapshot | None: ...
    async def set_credential_status(
        self, credential_id: str, status: CredentialStatus, *, reset_failures: bool
    ) -> CredentialSnapshot | None: ...
    # 「启用」用：回到 enabled、失败计数清零、去掉冷却截止时刻，保留 last_error；已停用的也恢复
    async def reset_credential_status(self, credential_id: str) -> CredentialSnapshot | None: ...
    # 换 Key 同时回到 enabled、失败计数清零、去掉冷却与 last_error
    async def replace_credential_secret(
        self, credential_id: str, *, secret_enc: str, secret_prefix: str
    ) -> CredentialSnapshot | None: ...
    async def delete_credential(self, credential_id: str) -> bool: ...

    async def update_endpoint(
        self, endpoint_id: str, changes: Mapping[str, Any]
    ) -> EndpointSnapshot | None: ...
    async def set_endpoint_status(
        self, endpoint_id: str, status: ResourceStatus
    ) -> EndpointSnapshot | None: ...
    async def record_endpoint_check(
        self, endpoint_id: str, health: EndpointHealth, status: ResourceStatus
    ) -> EndpointSnapshot | None: ...
    async def delete_endpoint(self, endpoint_id: str) -> bool: ...

    async def update_model(
        self, model_id: str, changes: Mapping[str, Any]
    ) -> ModelSnapshot | None: ...
    async def set_model_status(
        self, model_id: str, status: ResourceStatus
    ) -> ModelSnapshot | None: ...
    async def delete_model(self, model_id: str) -> bool: ...

    async def update_route(
        self, route_id: str, changes: Mapping[str, Any]
    ) -> RouteGroupSnapshot | None: ...
    async def set_route_status(
        self, route_id: str, status: ResourceStatus
    ) -> RouteGroupSnapshot | None: ...
    async def delete_route(self, route_id: str) -> bool: ...

    async def find_internal_references(self, query: ReferenceQuery) -> list[ExternalReference]: ...


class UsageQueryStore(Protocol):
    """计量流水的聚合与明细查询端口（usage_repo.py 实现），只读。"""

    async def summary(self, query: UsageQuery) -> UsageTotalsData: ...
    async def groups(
        self, query: UsageQuery, *, group_by: UsageGroupBy, limit: int
    ) -> UsageGroupsData: ...
    async def trend(
        self, query: UsageQuery, *, granularity: UsageGranularity, tz: str
    ) -> tuple[UsageTrendPointData, ...]: ...
    async def records(
        self, query: UsageQuery, *, cursor: str | None, limit: int
    ) -> UsageRecordPage: ...
    async def describe(self, group_by: UsageGroupBy, keys: Sequence[str]) -> dict[str, str]:
        """分组的名称，一条 IN 查询：模型取显示名，供应商取名称，凭据取「标签 · 前缀」。

        其他维度返回空字典；查不到的 key 不出现在结果里。
        """
        ...
