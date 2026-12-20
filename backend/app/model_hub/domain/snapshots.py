"""网关运行时使用的不可变配置快照（隔离 SQLAlchemy ORM 实体与路由/协议驱动层）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.model_hub.domain.enums import (
    AuthType,
    CredentialStatus,
    DataResidency,
    DialectKind,
    HostingType,
    ModelCapability,
    ModelCategory,
    ModelTier,
    ProtocolKind,
    ResourceStatus,
)


@dataclass(frozen=True, slots=True)
class ModelPricingSpec:
    """统一计价规格：同时支持四维百万 Token 单价与按字符/秒/页/张/次的非 Token 计量单价。"""

    input_per_1m_cny: float = 0.0
    output_per_1m_cny: float = 0.0
    reasoning_per_1m_cny: float | None = None
    cached_input_per_1m_cny: float | None = None
    unit_price_cny: float = 0.0
    unit_scale: float = 1.0

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> ModelPricingSpec:
        if not raw:
            return cls()
        return cls(
            input_per_1m_cny=float(raw.get("input_per_1m_cny", 0.0)),
            output_per_1m_cny=float(raw.get("output_per_1m_cny", 0.0)),
            reasoning_per_1m_cny=(
                float(raw["reasoning_per_1m_cny"])
                if raw.get("reasoning_per_1m_cny") is not None
                else None
            ),
            cached_input_per_1m_cny=(
                float(raw["cached_input_per_1m_cny"])
                if raw.get("cached_input_per_1m_cny") is not None
                else None
            ),
            unit_price_cny=float(raw.get("unit_price_cny", 0.0) or 0.0),
            unit_scale=max(1e-6, float(raw.get("unit_scale", 1.0) or 1.0)),
        )


@dataclass(frozen=True, slots=True)
class CredentialSnapshot:
    id: str
    provider_id: str
    label: str
    secret_enc: str
    secret_prefix: str
    weight: int = 100
    priority: int = 0
    status: CredentialStatus = CredentialStatus.ENABLED
    cooldown_until: datetime | None = None


@dataclass(frozen=True, slots=True)
class EndpointSnapshot:
    id: str
    provider_id: str
    name: str
    base_url: str
    max_concurrency: int = 16
    weight: int = 100
    status: ResourceStatus = ResourceStatus.ENABLED


@dataclass(frozen=True, slots=True)
class ProviderSnapshot:
    id: str
    preset_key: str
    name: str
    hosting_type: HostingType
    data_residency: DataResidency
    chat_protocol: ProtocolKind
    embed_protocol: ProtocolKind | None
    rerank_protocol: ProtocolKind | None
    dialect: DialectKind
    auth_type: AuthType
    base_url: str
    rerank_url: str | None = None
    proxy_url: str | None = None
    custom_headers_enc: str | None = None
    rate_limits: dict[str, int] = field(default_factory=dict)
    embed_batch_limit: int = 32
    status: ResourceStatus = ResourceStatus.ENABLED
    credentials: tuple[CredentialSnapshot, ...] = ()
    endpoints: tuple[EndpointSnapshot, ...] = ()


@dataclass(frozen=True, slots=True)
class ModelSnapshot:
    id: str
    provider_id: str
    category: ModelCategory
    model_name: str
    display_name: str
    tier: ModelTier
    capabilities: frozenset[ModelCapability] = frozenset()
    max_context_tokens: int = 32768
    max_output_tokens: int = 4096
    ttft_timeout_seconds: float = 15.0
    total_timeout_seconds: float = 180.0
    default_params: dict[str, Any] = field(default_factory=dict)
    pricing: ModelPricingSpec = field(default_factory=ModelPricingSpec)
    rate_limits: dict[str, int] = field(default_factory=dict)
    long_context_upgrade_model_id: str | None = None
    vision_upgrade_model_id: str | None = None
    protocol_override: ProtocolKind | None = None
    api_options: dict[str, Any] = field(default_factory=dict)
    status: ResourceStatus = ResourceStatus.ENABLED

    def resolve_protocol(self, provider_default: ProtocolKind | None) -> ProtocolKind | None:
        """优先采用模型级协议覆盖（支持同一供应商混挂 Chat Completions 与 Responses 等协议）。"""
        return self.protocol_override if self.protocol_override is not None else provider_default


@dataclass(frozen=True, slots=True)
class EmbeddingSpaceSnapshot:
    id: int
    name: str
    model_id: str
    model_version: str
    dims: int
    input_format: str = "passage_query"
    vector_type: str = "vector"


@dataclass(frozen=True, slots=True)
class RouteGroupSnapshot:
    id: str
    alias: str
    category: ModelCategory
    primary_model_id: str
    economy_model_id: str | None = None
    fallback_model_ids: tuple[str, ...] = ()
    max_data_residency: DataResidency = DataResidency.DOMESTIC
    status: ResourceStatus = ResourceStatus.ENABLED


@dataclass(frozen=True, slots=True)
class ResolvedCandidate:
    """经过路由引擎筛选出的单个可执行（模型 + 供应商）候选。"""

    model: ModelSnapshot
    provider: ProviderSnapshot
    transition: str = "direct"
    reason: str | None = None
