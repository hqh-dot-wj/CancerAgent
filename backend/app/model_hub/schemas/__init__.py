"""model_hub 管理面与连通性测试 Pydantic 请求/响应模型（前后端 OpenAPI 唯一契约源）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, SecretStr, model_validator

from app.core.schemas import BaseSchema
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

# 令牌桶突发量上限：需要更大的突发量时不配 burst，按 rpm 估算即可
MAX_RATE_LIMIT_BURST = 1000


def _check_rate_limits(value: dict[str, int]) -> dict[str, int]:
    # burst 是本地令牌桶容量；0 或负数在执行时会被当成没配，与填写的本意不符，直接拒绝
    burst = value.get("burst")
    if burst is not None and not 1 <= burst <= MAX_RATE_LIMIT_BURST:
        raise ValueError(f"burst 必须是 1 到 {MAX_RATE_LIMIT_BURST} 之间的整数")
    return value


RateLimits = Annotated[dict[str, int], AfterValidator(_check_rate_limits)]


class ModelTemplateOut(BaseSchema):
    model_name: str
    display_name: str
    category: ModelCategory
    tier: ModelTier
    max_context_tokens: int
    capabilities: list[ModelCapability]
    default_dims: int | None = None
    protocol_override: ProtocolKind | None = None


class ProviderPresetOut(BaseSchema):
    key: str
    display_name: str
    hosting_type: HostingType
    data_residency: DataResidency
    chat_protocol: ProtocolKind
    embed_protocol: ProtocolKind | None = None
    rerank_protocol: ProtocolKind | None = None
    dialect: DialectKind
    auth_type: AuthType
    default_base_url: str
    default_rerank_url: str | None = None
    embed_batch_limit: int
    # 不填限流时后端实际会用的值，前端在限流框里显示
    default_rate_limits: dict[str, int]
    recommended_models: list[ModelTemplateOut]


class CredentialCreateIn(BaseSchema):
    label: str = Field(default="primary", max_length=128)
    api_key: SecretStr = Field(min_length=1)
    weight: int = Field(default=100, ge=1, le=1000)
    priority: int = Field(default=0, ge=0, le=100)


class CredentialOut(BaseSchema):
    id: str
    provider_id: str
    label: str
    secret_prefix: str
    weight: int
    priority: int
    status: CredentialStatus
    cooldown_until: datetime | None = None
    # v2：凭据表的「连续失败」「最近错误」两列；失败计数为 0 时界面不显示最近错误
    consecutive_failures: int
    last_error: str | None


class EndpointCreateIn(BaseSchema):
    name: str = Field(min_length=1, max_length=128)
    base_url: str = Field(min_length=1, max_length=512)
    max_concurrency: int = Field(default=16, ge=1, le=1024)
    weight: int = Field(default=100, ge=1, le=1000)


class EndpointOut(BaseSchema):
    id: str
    provider_id: str
    name: str
    base_url: str
    max_concurrency: int
    weight: int
    status: ResourceStatus
    # v2：最近一次健康检查（docs/design/model-hub-v2.md 第 6.4 节）
    last_latency_ms: float | None
    last_checked_at: datetime | None
    last_error: str | None


class ProviderCreateIn(BaseSchema):
    preset_key: str = Field(default="qwen", max_length=64)
    name: str = Field(min_length=1, max_length=128)
    hosting_type: HostingType | None = None
    data_residency: DataResidency | None = None
    chat_protocol: ProtocolKind | None = None
    embed_protocol: ProtocolKind | None = None
    rerank_protocol: ProtocolKind | None = None
    dialect: DialectKind | None = None
    auth_type: AuthType | None = None
    base_url: str | None = Field(default=None, max_length=512)
    rerank_url: str | None = Field(default=None, max_length=512)
    proxy_url: str | None = Field(default=None, max_length=512)
    custom_headers: dict[str, str] | None = None
    rate_limits: RateLimits = Field(default_factory=dict)
    embed_batch_limit: int | None = Field(default=None, ge=1, le=512)
    initial_api_key: SecretStr | None = Field(
        default=None,
        description="可选：创建供应商时一并录入首个主 API Key",
    )


class ProviderOut(BaseSchema):
    id: str
    preset_key: str
    name: str
    hosting_type: HostingType
    data_residency: DataResidency
    chat_protocol: ProtocolKind
    embed_protocol: ProtocolKind | None = None
    rerank_protocol: ProtocolKind | None = None
    dialect: DialectKind
    auth_type: AuthType
    base_url: str
    rerank_url: str | None = None
    proxy_url: str | None = None
    rate_limits: dict[str, int]
    embed_batch_limit: int
    status: ResourceStatus
    credentials: list[CredentialOut]
    endpoints: list[EndpointOut]
    # 只有请求头名称，不返回值；编辑供应商时回显
    custom_header_names: list[str]


class PricingConfigIn(BaseSchema):
    input_per_1m_cny: float = Field(default=0.0, ge=0.0)
    output_per_1m_cny: float = Field(default=0.0, ge=0.0)
    reasoning_per_1m_cny: float | None = Field(default=None, ge=0.0)
    cached_input_per_1m_cny: float | None = Field(default=None, ge=0.0)
    unit_price_cny: float = Field(
        default=0.0,
        ge=0.0,
        description="非 Token 计量单价（如每张图像、每页 OCR、每万字符 TTS、每秒音频）",
    )
    unit_scale: float = Field(
        default=1.0,
        gt=0.0,
        description="非 Token 计价步长（例如按每 10000 字符计价则填 10000）",
    )


class ModelCreateIn(BaseSchema):
    provider_id: str
    category: ModelCategory
    model_name: str = Field(min_length=1, max_length=256)
    display_name: str = Field(min_length=1, max_length=128)
    tier: ModelTier = ModelTier.BALANCED
    capabilities: list[ModelCapability] = Field(default_factory=list)
    max_context_tokens: int = Field(default=32768, ge=512)
    max_output_tokens: int = Field(default=4096, ge=64)
    ttft_timeout_seconds: float = Field(default=15.0, ge=1.0, le=300.0)
    total_timeout_seconds: float = Field(default=180.0, ge=5.0, le=1800.0)
    default_params: dict[str, Any] = Field(default_factory=dict)
    pricing: PricingConfigIn = Field(default_factory=PricingConfigIn)
    rate_limits: RateLimits = Field(default_factory=dict)
    long_context_upgrade_model_id: str | None = None
    vision_upgrade_model_id: str | None = None
    protocol_override: ProtocolKind | None = Field(
        default=None,
        description="可选：模型级协议覆盖（如同一 OpenAI 供应商下单独启用 openai_responses）",
    )
    api_options: dict[str, Any] = Field(
        default_factory=dict,
        description="可选：模型级路由选项（如 Azure api_version/deployment 或 endpoint_path）",
    )


class ModelOut(BaseSchema):
    id: str
    provider_id: str
    category: ModelCategory
    model_name: str
    display_name: str
    tier: ModelTier
    capabilities: list[ModelCapability]
    max_context_tokens: int
    max_output_tokens: int
    ttft_timeout_seconds: float
    total_timeout_seconds: float
    default_params: dict[str, Any]
    pricing: PricingConfigIn
    rate_limits: dict[str, int]
    long_context_upgrade_model_id: str | None = None
    vision_upgrade_model_id: str | None = None
    protocol_override: ProtocolKind | None = None
    api_options: dict[str, Any] = Field(default_factory=dict)
    status: ResourceStatus
    # v2：没有 model.manage 的人看不到供应商列表，模型接口直接带上供应商名
    provider_name: str
    # 没有数据库的装配（内存存储）里为空
    updated_at: datetime | None


# pgvector 的 HNSW 索引维度上限：vector 2000，halfvec 4000
MAX_INDEXABLE_DIMS: dict[str, int] = {"vector": 2000, "halfvec": 4000}
MIN_SPACE_DIMS = 32


class EmbeddingSpaceCreateIn(BaseSchema):
    name: str = Field(min_length=1, max_length=128)
    model_id: str
    model_version: str = Field(default="v1", max_length=64)
    # 不填时向模型发一次探针，按实际返回的维度建
    dims: int | None = Field(default=None, ge=MIN_SPACE_DIMS, le=4000)
    input_format: str = Field(default="passage_query", max_length=64)
    vector_type: Literal["vector", "halfvec"] = "vector"

    @model_validator(mode="after")
    def _check_indexable_dims(self) -> EmbeddingSpaceCreateIn:
        # 超过上限的空间建不了分区索引，知识库用它时才报错就晚了
        limit = MAX_INDEXABLE_DIMS[self.vector_type]
        if self.dims is not None and self.dims > limit:
            raise ValueError(
                f"{self.vector_type} 类型最多 {limit} 维才能建索引；更高维度请选 halfvec"
            )
        return self


class EmbeddingSpaceOut(BaseSchema):
    id: int
    name: str
    model_id: str
    model_version: str
    dims: int
    input_format: str
    vector_type: str


class ModelRouteCreateIn(BaseSchema):
    alias: str = Field(pattern=r"^@[a-z0-9][a-z0-9._/-]*$", max_length=128)
    category: ModelCategory
    primary_model_id: str
    economy_model_id: str | None = None
    fallback_model_ids: list[str] = Field(default_factory=list)
    max_data_residency: DataResidency = DataResidency.DOMESTIC
    description: str | None = Field(default=None, max_length=256)


class ModelRouteOut(BaseSchema):
    id: str
    alias: str
    category: ModelCategory
    primary_model_id: str
    economy_model_id: str | None = None
    fallback_model_ids: list[str]
    max_data_residency: DataResidency
    status: ResourceStatus
    # v2：描述建时就写入了，以前没返回
    description: str | None
    updated_at: datetime | None


class ConnectivityTestOut(BaseSchema):
    ok: bool
    model_id: str
    category: ModelCategory
    latency_ms: float
    detail: str
    credential_id: str | None = None
    endpoint_url: str | None = None
