"""model_hub ORM 表定义（对齐 docs/architecture.md 第 8.2/8.3 节并扩展多 Key/自建/路由能力）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, TimestampMixin
from app.core.utils.ids import new_prefixed_id, uuid7


class ProviderTable(Base, TimestampMixin):
    """模型供应商/自建集群接入源表（provider）。"""

    __tablename__ = "provider"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_prefixed_id("prv"),
    )
    preset_key: Mapped[str] = mapped_column(String(64), nullable=False, default="custom_openai")
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    hosting_type: Mapped[str] = mapped_column(String(32), nullable=False)
    data_residency: Mapped[str] = mapped_column(String(32), nullable=False)
    chat_protocol: Mapped[str] = mapped_column(String(32), nullable=False)
    embed_protocol: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rerank_protocol: Mapped[str | None] = mapped_column(String(32), nullable=True)
    dialect: Mapped[str] = mapped_column(String(32), nullable=False, default="standard")
    auth_type: Mapped[str] = mapped_column(String(32), nullable=False, default="bearer")
    base_url: Mapped[str] = mapped_column(String(512), nullable=False)
    rerank_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    proxy_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    custom_headers_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    rate_limits: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    embed_batch_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=32)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="enabled", index=True)

    credentials: Mapped[list[ProviderCredentialTable]] = relationship(
        "ProviderCredentialTable",
        lazy="raise_on_sql",
        order_by="ProviderCredentialTable.priority.asc()",
        viewonly=True,
    )
    endpoints: Mapped[list[ProviderEndpointTable]] = relationship(
        "ProviderEndpointTable",
        lazy="raise_on_sql",
        viewonly=True,
    )


class ProviderCredentialTable(Base, TimestampMixin):
    """供应商多 Key 凭证池表（provider_credential，密钥使用信封加密）。"""

    __tablename__ = "provider_credential"
    __table_args__ = (Index("ix_provider_credential_provider_status", "provider_id", "status"),)

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_prefixed_id("cred"),
    )
    provider_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("provider.id", ondelete="CASCADE"),
        nullable=False,
    )
    label: Mapped[str] = mapped_column(String(128), nullable=False, default="default")
    secret_enc: Mapped[str] = mapped_column(Text, nullable=False)
    secret_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    weight: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="enabled")
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String(512), nullable=True)


class ProviderEndpointTable(Base, TimestampMixin):
    """自建推理集群多实例节点表（provider_endpoint）。"""

    __tablename__ = "provider_endpoint"
    __table_args__ = (Index("ix_provider_endpoint_provider_status", "provider_id", "status"),)

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_prefixed_id("ep"),
    )
    provider_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("provider.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    base_url: Mapped[str] = mapped_column(String(512), nullable=False)
    max_concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=16)
    weight: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="enabled")
    last_latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(512), nullable=True)


class ModelTable(Base, TimestampMixin):
    """物理模型表（model：三维分类 category + capabilities + tier）。"""

    __tablename__ = "model"
    __table_args__ = (Index("ix_model_category_status", "category", "status"),)

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_prefixed_id("mdl"),
    )
    provider_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("provider.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[str] = mapped_column(String(256), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    tier: Mapped[str] = mapped_column(String(32), nullable=False, default="balanced")
    capabilities: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    max_context_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=32768)
    max_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=4096)
    ttft_timeout_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=15.0)
    total_timeout_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=180.0)
    default_params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    pricing: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    rate_limits: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    long_context_upgrade_model_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    vision_upgrade_model_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    protocol_override: Mapped[str | None] = mapped_column(String(32), nullable=True)
    api_options: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="enabled")


class EmbeddingSpaceTable(Base):
    """不可变向量空间表（embedding_space，整数主键用于 chunk_vector LIST 分区）。"""

    __tablename__ = "embedding_space"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    model_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("model.id", ondelete="RESTRICT"),
        nullable=False,
    )
    model_version: Mapped[str] = mapped_column(String(64), nullable=False, default="v1")
    dims: Mapped[int] = mapped_column(Integer, nullable=False)
    input_format: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="passage_query",
    )
    vector_type: Mapped[str] = mapped_column(String(16), nullable=False, default="vector")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(tz=UTC),
        server_default=func.now(),
    )


class ModelRouteTable(Base, TimestampMixin):
    """逻辑模型别名与主备升降级编排表（model_route，如 @default/chat）。"""

    __tablename__ = "model_route"

    id: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        default=lambda: new_prefixed_id("mrt"),
    )
    alias: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    primary_model_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("model.id", ondelete="RESTRICT"),
        nullable=False,
    )
    economy_model_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fallback_model_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    max_data_residency: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="overseas",
    )
    description: Mapped[str | None] = mapped_column(String(256), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="enabled")


class ModelUsageLogTable(Base):
    """模型网关调用计量与升降级追溯流水表（model_usage_log，只追加）。"""

    __tablename__ = "model_usage_log"
    __table_args__ = (
        Index("ix_model_usage_agent_created", "agent_id", "created_at"),
        Index("ix_model_usage_dept_created", "department_id", "created_at"),
        Index("ix_model_usage_model_created", "model_id", "created_at"),
        # 部分唯一索引：只约束带幂等键的行，普通调用的空值不进索引
        Index(
            "uq_model_usage_log_idempotency_key",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        # 用量查询（docs/design/model-hub-v2.md 第 2.2 节）：流水只追加，全局时间范围用 BRIN
        Index("ix_model_usage_created_brin", "created_at", postgresql_using="brin"),
        Index(
            "ix_model_usage_kb_created",
            "kb_id",
            "created_at",
            postgresql_where=text("kb_id IS NOT NULL"),
        ),
        Index("ix_model_usage_provider_created", "provider_id", "created_at"),
        Index(
            "ix_model_usage_cred_created",
            "credential_id",
            "created_at",
            postgresql_where=text("credential_id IS NOT NULL"),
        ),
        Index(
            "ix_model_usage_user_created",
            "user_id",
            "created_at",
            postgresql_where=text("user_id IS NOT NULL"),
        ),
        Index(
            "ix_model_usage_target_created",
            "requested_target",
            "created_at",
            postgresql_where=text("requested_target IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid7)
    # 失败发生在选出候选之前时没有供应商和模型可记，两列为空
    provider_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    credential_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    department_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    run_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reasoning_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cached_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_usage: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    billing_unit: Mapped[str] = mapped_column(String(32), nullable=False, default="tokens")
    unit_quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    usage_metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    cost_cny: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    ttft_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    transition: Mapped[str] = mapped_column(String(32), nullable=False, default="direct")
    transition_reason: Mapped[str | None] = mapped_column(String(256), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ok")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # 归属与请求目标；不加外键：模型中心不能依赖知识库。上线前的历史流水这几列为空
    kb_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    document_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    purpose: Mapped[str | None] = mapped_column(String(32), nullable=True)
    requested_target: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(tz=UTC),
        server_default=func.now(),
    )
