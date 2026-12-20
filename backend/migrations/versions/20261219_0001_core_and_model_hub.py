"""Initial core (audit_log, outbox) and model_hub schema.

Revision ID: 20261219_0001
Revises:
Create Date: 2026-12-19 21:05:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261219_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "audit_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("action", sa.String(128), nullable=False),
        sa.Column("resource_type", sa.String(64), nullable=False),
        sa.Column("resource_id", sa.String(128), nullable=False),
        sa.Column("summary", postgresql.JSONB(), nullable=False),
        sa.Column("ip", sa.String(64), nullable=True),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column(
            "at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_audit_log_resource_at", "audit_log", ["resource_type", "resource_id", "at"]
    )
    op.create_index("ix_audit_log_actor_at", "audit_log", ["actor_id", "at"])

    op.create_table(
        "outbox",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("topic", sa.String(128), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(512), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_outbox_unpublished_created", "outbox", ["published_at", "created_at"])

    op.create_table(
        "provider",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("preset_key", sa.String(64), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("hosting_type", sa.String(32), nullable=False),
        sa.Column("data_residency", sa.String(32), nullable=False),
        sa.Column("chat_protocol", sa.String(32), nullable=False),
        sa.Column("embed_protocol", sa.String(32), nullable=True),
        sa.Column("rerank_protocol", sa.String(32), nullable=True),
        sa.Column("dialect", sa.String(32), nullable=False),
        sa.Column("auth_type", sa.String(32), nullable=False),
        sa.Column("base_url", sa.String(512), nullable=False),
        sa.Column("rerank_url", sa.String(512), nullable=True),
        sa.Column("proxy_url", sa.String(512), nullable=True),
        sa.Column("custom_headers_enc", sa.Text(), nullable=True),
        sa.Column("rate_limits", postgresql.JSONB(), nullable=False),
        sa.Column("embed_batch_limit", sa.Integer(), nullable=False, server_default="32"),
        sa.Column("status", sa.String(32), nullable=False, server_default="enabled"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_provider_status", "provider", ["status"])

    op.create_table(
        "provider_credential",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "provider_id",
            sa.String(64),
            sa.ForeignKey("provider.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column("secret_enc", sa.Text(), nullable=False),
        sa.Column("secret_prefix", sa.String(32), nullable=False),
        sa.Column("weight", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(32), nullable=False, server_default="enabled"),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(512), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_provider_credential_provider_status",
        "provider_credential",
        ["provider_id", "status"],
    )

    op.create_table(
        "provider_endpoint",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "provider_id",
            sa.String(64),
            sa.ForeignKey("provider.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("base_url", sa.String(512), nullable=False),
        sa.Column("max_concurrency", sa.Integer(), nullable=False, server_default="16"),
        sa.Column("weight", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("status", sa.String(32), nullable=False, server_default="enabled"),
        sa.Column("last_latency_ms", sa.Float(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(512), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_provider_endpoint_provider_status", "provider_endpoint", ["provider_id", "status"]
    )

    op.create_table(
        "model",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "provider_id",
            sa.String(64),
            sa.ForeignKey("provider.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("model_name", sa.String(256), nullable=False),
        sa.Column("display_name", sa.String(128), nullable=False),
        sa.Column("tier", sa.String(32), nullable=False, server_default="balanced"),
        sa.Column("capabilities", postgresql.JSONB(), nullable=False),
        sa.Column("max_context_tokens", sa.Integer(), nullable=False, server_default="32768"),
        sa.Column("max_output_tokens", sa.Integer(), nullable=False, server_default="4096"),
        sa.Column("ttft_timeout_seconds", sa.Float(), nullable=False, server_default="15.0"),
        sa.Column("total_timeout_seconds", sa.Float(), nullable=False, server_default="180.0"),
        sa.Column("default_params", postgresql.JSONB(), nullable=False),
        sa.Column("pricing", postgresql.JSONB(), nullable=False),
        sa.Column("rate_limits", postgresql.JSONB(), nullable=False),
        sa.Column("long_context_upgrade_model_id", sa.String(64), nullable=True),
        sa.Column("vision_upgrade_model_id", sa.String(64), nullable=True),
        sa.Column("protocol_override", sa.String(32), nullable=True),
        sa.Column("api_options", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="enabled"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_model_provider_id", "model", ["provider_id"])
    op.create_index("ix_model_category_status", "model", ["category", "status"])

    op.create_table(
        "embedding_space",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column(
            "model_id",
            sa.String(64),
            sa.ForeignKey("model.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("model_version", sa.String(64), nullable=False),
        sa.Column("dims", sa.Integer(), nullable=False),
        sa.Column("input_format", sa.String(64), nullable=False),
        sa.Column("vector_type", sa.String(16), nullable=False, server_default="vector"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )

    op.create_table(
        "model_route",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("alias", sa.String(128), nullable=False, unique=True),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column(
            "primary_model_id",
            sa.String(64),
            sa.ForeignKey("model.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("economy_model_id", sa.String(64), nullable=True),
        sa.Column("fallback_model_ids", postgresql.JSONB(), nullable=False),
        sa.Column("max_data_residency", sa.String(32), nullable=False),
        sa.Column("description", sa.String(256), nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="enabled"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )

    op.create_table(
        "model_usage_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("provider_id", sa.String(64), nullable=False),
        sa.Column("model_id", sa.String(64), nullable=False),
        sa.Column("credential_id", sa.String(64), nullable=True),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("agent_id", sa.String(64), nullable=True),
        sa.Column("agent_version_id", sa.String(64), nullable=True),
        sa.Column("user_id", sa.String(64), nullable=True),
        sa.Column("department_id", sa.String(64), nullable=True),
        sa.Column("conversation_id", sa.String(64), nullable=True),
        sa.Column("run_id", sa.String(64), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cached_input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated_usage", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("billing_unit", sa.String(32), nullable=False, server_default="tokens"),
        sa.Column("unit_quantity", sa.Float(), nullable=False, server_default="0"),
        sa.Column("usage_metrics", postgresql.JSONB(), nullable=False),
        sa.Column("cost_cny", sa.Float(), nullable=False, server_default="0"),
        sa.Column("ttft_ms", sa.Float(), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("transition", sa.String(32), nullable=False, server_default="direct"),
        sa.Column("transition_reason", sa.String(256), nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="ok"),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_model_usage_agent_created", "model_usage_log", ["agent_id", "created_at"])
    op.create_index(
        "ix_model_usage_dept_created", "model_usage_log", ["department_id", "created_at"]
    )
    op.create_index("ix_model_usage_model_created", "model_usage_log", ["model_id", "created_at"])
    op.create_index("ix_model_usage_log_run_id", "model_usage_log", ["run_id"])


def downgrade() -> None:
    op.drop_table("model_usage_log")
    op.drop_table("model_route")
    op.drop_table("embedding_space")
    op.drop_table("model")
    op.drop_table("provider_endpoint")
    op.drop_table("provider_credential")
    op.drop_table("provider")
    op.drop_table("outbox")
    op.drop_table("audit_log")
