"""管理接口的请求与响应（docs/design/model-hub-v2.md 第 6 节）。

修改接口用 PATCH：字段不传 = 不改；可空字段显式传 null = 清空，用 model_fields_set 区分。
供应商的预设、托管类型、鉴权方式，模型的供应商、类别、模型名，路由的别名、类别都不能改。
"""

from __future__ import annotations

from typing import Any

from pydantic import Field, SecretStr

from app.core.schemas import BaseSchema
from app.model_hub.domain.enums import (
    DataResidency,
    DialectKind,
    ModelCapability,
    ModelTier,
    ProtocolKind,
)
from app.model_hub.domain.references import ReferenceKind
from app.model_hub.schemas import ConnectivityTestOut, PricingConfigIn, RateLimits

__all__ = [
    "CredentialRotateIn",
    "CredentialUpdateIn",
    "EndpointUpdateIn",
    "ModelUpdateIn",
    "ProviderUpdateIn",
    "ReferenceOut",
    "ReferencesOut",
    "RouteTestOut",
    "RouteUpdateIn",
]


class ProviderUpdateIn(BaseSchema):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    data_residency: DataResidency | None = None
    chat_protocol: ProtocolKind | None = None
    embed_protocol: ProtocolKind | None = None
    rerank_protocol: ProtocolKind | None = None
    dialect: DialectKind | None = None
    base_url: str | None = Field(default=None, max_length=512)
    rerank_url: str | None = Field(default=None, max_length=512)
    proxy_url: str | None = Field(default=None, max_length=512)
    custom_headers: dict[str, str] | None = None
    rate_limits: RateLimits | None = None
    embed_batch_limit: int | None = Field(default=None, ge=1, le=512)


class CredentialUpdateIn(BaseSchema):
    label: str | None = Field(default=None, min_length=1, max_length=128)
    weight: int | None = Field(default=None, ge=1, le=1000)
    priority: int | None = Field(default=None, ge=0, le=100)


class CredentialRotateIn(BaseSchema):
    api_key: SecretStr = Field(min_length=1)


class EndpointUpdateIn(BaseSchema):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    base_url: str | None = Field(default=None, min_length=1, max_length=512)
    max_concurrency: int | None = Field(default=None, ge=1, le=1024)
    weight: int | None = Field(default=None, ge=1, le=1000)


class ModelUpdateIn(BaseSchema):
    display_name: str | None = Field(default=None, min_length=1, max_length=128)
    tier: ModelTier | None = None
    capabilities: list[ModelCapability] | None = None
    max_context_tokens: int | None = Field(default=None, ge=512)
    max_output_tokens: int | None = Field(default=None, ge=64)
    ttft_timeout_seconds: float | None = Field(default=None, ge=1.0, le=300.0)
    total_timeout_seconds: float | None = Field(default=None, ge=5.0, le=1800.0)
    # 被向量空间引用的模型不能改 dims（409 MODEL_HUB_FIELD_LOCKED）
    default_params: dict[str, Any] | None = None
    # 单价只影响之后的调用，已记的费用不变
    pricing: PricingConfigIn | None = None
    rate_limits: RateLimits | None = None
    long_context_upgrade_model_id: str | None = None
    vision_upgrade_model_id: str | None = None
    protocol_override: ProtocolKind | None = None
    api_options: dict[str, Any] | None = None


class RouteUpdateIn(BaseSchema):
    primary_model_id: str | None = None
    economy_model_id: str | None = None
    fallback_model_ids: list[str] | None = None
    max_data_residency: DataResidency | None = None
    description: str | None = Field(default=None, max_length=256)


class ReferenceOut(BaseSchema):
    """一处引用；kind 的前三项（route、embedding_space、model）是模型中心内部的。"""

    kind: ReferenceKind
    id: str
    label: str
    field: str
    target: str


class ReferencesOut(BaseSchema):
    items: list[ReferenceOut]


class RouteTestOut(ConnectivityTestOut):
    """路由测试走完整规划（允许备用）：served_model_id 是实际落到的模型。"""

    served_model_id: str | None
    transition: str | None
