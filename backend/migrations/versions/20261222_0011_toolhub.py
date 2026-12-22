"""工具中心的六张表：installed_tool、tool_operation、tool_binding、tool_binding_operation、
http_credential、egress_rule。

Revision ID: 20261222_0011
Revises: 20261222_0010
Create Date: 2026-12-22 22:00:00

- 设计见 docs/design/toolhub-v1.md 第 2 节。表、约束、索引名与 app/toolhub/tables.py 经命名约定
  生成的名字一致，全部显式写出；
- installed_tool.next_sync_at 是部分索引，只含启用的工具，定时同步按它取到期的工具；
- tool_binding.tool_id 是 RESTRICT：有绑定的工具删不掉，服务层先删绑定（7.3）；
  操作随工具、绑定的操作随绑定级联删除。agent_id 都不设外键：toolhub 不认识 agent 的表；
- 工具的授权行（resource_grant，resource_type = 'tool'）由注册时的服务写入，迁移不补；
- 降级删掉六张表，再删掉全部 resource_type = 'tool' 的授权行：工具都没了，这些行只会留在
  主体的授权列表里。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261222_0011"
down_revision = "20261222_0010"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()
NOW = sa.text("now()")
ID = sa.String(64)
HASH = sa.CHAR(64)

TOOL_TABLE = "installed_tool"
OPERATION_TABLE = "tool_operation"
BINDING_TABLE = "tool_binding"
BINDING_OPERATION_TABLE = "tool_binding_operation"
CREDENTIAL_TABLE = "http_credential"
EGRESS_TABLE = "egress_rule"

# 和 app/iam/permissions.py 的 ResourceType.TOOL 一致；迁移不导入应用代码
_DELETE_TOOL_GRANTS_SQL = "DELETE FROM resource_grant WHERE resource_type = 'tool'"

# 迁移编写时的枚举快照（app/toolhub/enums.py）与 CHECK 表达式（app/toolhub/tables.py）
_TOOL_CHECKS = {
    "type": "type IN ('mcp')",
    "source": "source IN ('manual')",
    "status": "status IN ('enabled', 'disabled', 'revoked')",
    "auth_kind": "auth_kind IN ('none', 'bearer', 'headers')",
    "credential_mode": "credential_mode IN ('shared', 'per_binding')",
    "sync_status": "sync_status IN ('ok', 'failed')",
    "mcp_server": (
        "type <> 'mcp' OR (server_origin IS NOT NULL AND server_url_enc IS NOT NULL "
        "AND server_url_hint IS NOT NULL)"
    ),
    "auth_header_names": (
        "CASE WHEN jsonb_typeof(auth_header_names) <> 'array' THEN false "
        "WHEN auth_kind = 'headers' THEN jsonb_array_length(auth_header_names) BETWEEN 1 AND 5 "
        "ELSE jsonb_array_length(auth_header_names) = 0 END"
    ),
    "secret": "(auth_kind = 'none') = (secret_enc IS NULL)",
    "secret_hint": "(secret_enc IS NULL) = (secret_hint IS NULL)",
    "credential_mode_auth": "credential_mode = 'shared' OR auth_kind <> 'none'",
    "timeout_ms": "timeout_ms BETWEEN 1000 AND 300000",
    "max_concurrency": "max_concurrency BETWEEN 1 AND 100",
    "rate_limit_per_minute": "rate_limit_per_minute BETWEEN 1 AND 6000",
    "sync_failures": "sync_failures >= 0",
    "sync_warnings": "jsonb_typeof(sync_warnings) = 'array'",
}
_OPERATION_CHECKS = {
    "name": "name ~ '^[A-Za-z0-9_.-]{1,128}$' AND name NOT IN ('.', '..')",
    "review_status": "review_status IN ('approved', 'pending', 'changed', 'removed')",
    "side_effect_source": "side_effect_source IN ('annotation', 'admin')",
    "approved_pair": (
        "(approved_definition IS NULL) = (approved_hash IS NULL) "
        "AND (approved_hash IS NULL) = (approved_at IS NULL)"
    ),
    "review": (
        "CASE review_status "
        "WHEN 'approved' THEN approved_hash IS NOT NULL AND approved_hash = current_hash "
        "WHEN 'pending' THEN approved_hash IS NULL "
        "WHEN 'changed' THEN approved_hash IS NOT NULL AND approved_hash <> current_hash "
        "ELSE true END"
    ),
    "position": "position >= 0",
    "warnings": "jsonb_typeof(warnings) = 'array'",
}
_BINDING_CHECKS = {
    "alias": "alias ~ '^[a-z](?:[a-z0-9_]{0,14}[a-z0-9])?$'",
    "secret_hint": "(secret_enc IS NULL) = (secret_hint IS NULL)",
    "rate_limit_per_minute": (
        "rate_limit_per_minute IS NULL OR rate_limit_per_minute BETWEEN 1 AND 6000"
    ),
    "config_override": "jsonb_typeof(config_override) = 'object'",
}
_BINDING_OPERATION_CHECKS = {
    "function_name": "function_name ~ '^[a-zA-Z][a-zA-Z0-9_]{0,63}$'",
}
_CREDENTIAL_CHECKS = {
    "kind": "kind IN ('bearer', 'basic', 'header')",
    "header_name": "(kind = 'header') = (header_name IS NOT NULL)",
}
_EGRESS_CHECKS = {
    "scheme": "scheme IN ('https', 'http')",
    "port": "port BETWEEN 1 AND 65535",
    "path_prefix": "path_prefix LIKE '/%'",
}


def _checks(table: str, checks: dict[str, str]) -> list[sa.CheckConstraint]:
    return [
        sa.CheckConstraint(expression, name=op.f(f"ck_{table}_{name}"))
        for name, expression in checks.items()
    ]


def _timestamps() -> list[sa.Column[object]]:
    """TimestampMixin、VersionedMixin 的三列。"""
    return [
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
    ]


def _create_installed_tool() -> None:
    op.create_table(
        TOOL_TABLE,
        sa.Column("id", ID, nullable=False),
        sa.Column("name", sa.String(50), nullable=False),
        sa.Column("description", sa.String(500), nullable=True),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("server_origin", sa.String(255), nullable=True),
        sa.Column("server_url_enc", sa.Text(), nullable=True),
        sa.Column("server_url_hint", sa.String(255), nullable=True),
        sa.Column("auth_kind", sa.String(16), nullable=False),
        sa.Column("auth_header_names", JSONB, nullable=False),
        sa.Column("secret_enc", sa.Text(), nullable=True),
        sa.Column("secret_hint", sa.String(128), nullable=True),
        sa.Column("credential_mode", sa.String(16), nullable=False),
        sa.Column("protocol_version", sa.String(16), nullable=True),
        sa.Column("server_discovery", JSONB, nullable=True),
        sa.Column("server_info", JSONB, nullable=True),
        sa.Column("timeout_ms", sa.Integer(), nullable=False),
        sa.Column("max_concurrency", sa.Integer(), nullable=False),
        sa.Column("rate_limit_per_minute", sa.Integer(), nullable=False),
        sa.Column("sync_status", sa.String(16), nullable=False),
        sa.Column("sync_warnings", JSONB, nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sync_failures", sa.Integer(), nullable=False),
        sa.Column("last_sync_error", sa.String(512), nullable=True),
        sa.Column("last_call_error", sa.String(512), nullable=True),
        sa.Column("last_call_error_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("package_id", sa.String(128), nullable=True),
        sa.Column("package_version", sa.String(64), nullable=True),
        sa.Column("sha256", HASH, nullable=True),
        sa.Column("manifest", JSONB, nullable=True),
        sa.Column("created_by", ID, nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_installed_tool")),
        sa.UniqueConstraint("name", name=op.f("uq_installed_tool_name")),
        *_checks(TOOL_TABLE, _TOOL_CHECKS),
    )
    op.create_index("ix_installed_tool_status", TOOL_TABLE, ["status"])
    op.create_index(
        "ix_installed_tool_next_sync_at",
        TOOL_TABLE,
        ["next_sync_at"],
        postgresql_where=sa.text("status = 'enabled'"),
    )


def _create_tool_operation() -> None:
    op.create_table(
        OPERATION_TABLE,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("tool_id", ID, nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("current_definition", JSONB, nullable=False),
        sa.Column("current_hash", HASH, nullable=False),
        sa.Column("approved_definition", JSONB, nullable=True),
        sa.Column("approved_hash", HASH, nullable=True),
        sa.Column("review_status", sa.String(16), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("side_effect", sa.Boolean(), nullable=False),
        sa.Column("side_effect_source", sa.String(16), nullable=False),
        sa.Column("warnings", JSONB, nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_by", ID, nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tool_operation")),
        sa.ForeignKeyConstraint(
            ["tool_id"],
            ["installed_tool.id"],
            name=op.f("fk_tool_operation_tool_id_installed_tool"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tool_id", "name", name=op.f("uq_tool_operation_tool_name")),
        *_checks(OPERATION_TABLE, _OPERATION_CHECKS),
    )


def _create_tool_binding() -> None:
    op.create_table(
        BINDING_TABLE,
        sa.Column("id", ID, nullable=False),
        sa.Column("agent_id", UUID, nullable=False),
        sa.Column("tool_id", ID, nullable=False),
        sa.Column("alias", sa.String(16), nullable=False),
        sa.Column("require_confirmation", sa.Boolean(), nullable=False),
        sa.Column("secret_enc", sa.Text(), nullable=True),
        sa.Column("secret_hint", sa.String(128), nullable=True),
        sa.Column("config_override", JSONB, nullable=False),
        sa.Column("rate_limit_per_minute", sa.Integer(), nullable=True),
        sa.Column("created_by", ID, nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tool_binding")),
        sa.ForeignKeyConstraint(
            ["tool_id"],
            ["installed_tool.id"],
            name=op.f("fk_tool_binding_tool_id_installed_tool"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("agent_id", "alias", name=op.f("uq_tool_binding_agent_alias")),
        *_checks(BINDING_TABLE, _BINDING_CHECKS),
    )
    op.create_index("ix_tool_binding_tool_id", BINDING_TABLE, ["tool_id"])


def _create_tool_binding_operation() -> None:
    op.create_table(
        BINDING_OPERATION_TABLE,
        sa.Column("binding_id", ID, nullable=False),
        sa.Column("operation", sa.String(128), nullable=False),
        sa.Column("agent_id", UUID, nullable=False),
        sa.Column("function_name", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("binding_id", "operation", name=op.f("pk_tool_binding_operation")),
        sa.ForeignKeyConstraint(
            ["binding_id"],
            ["tool_binding.id"],
            name=op.f("fk_tool_binding_operation_binding_id_tool_binding"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "agent_id",
            "function_name",
            name=op.f("uq_tool_binding_operation_agent_function"),
        ),
        *_checks(BINDING_OPERATION_TABLE, _BINDING_OPERATION_CHECKS),
    )


def _create_http_credential() -> None:
    op.create_table(
        CREDENTIAL_TABLE,
        sa.Column("id", ID, nullable=False),
        sa.Column("agent_id", UUID, nullable=False),
        sa.Column("name", sa.String(50), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("header_name", sa.String(64), nullable=True),
        sa.Column("secret_enc", sa.Text(), nullable=False),
        sa.Column("secret_hint", sa.String(128), nullable=False),
        sa.Column("allowed_origin", sa.String(255), nullable=False),
        sa.Column("created_by", ID, nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_http_credential")),
        sa.UniqueConstraint("agent_id", "name", name=op.f("uq_http_credential_agent_name")),
        *_checks(CREDENTIAL_TABLE, _CREDENTIAL_CHECKS),
    )


def _create_egress_rule() -> None:
    op.create_table(
        EGRESS_TABLE,
        sa.Column("id", ID, nullable=False),
        sa.Column("scheme", sa.String(8), nullable=False),
        sa.Column("host", sa.String(253), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("path_prefix", sa.String(255), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("note", sa.String(200), nullable=True),
        sa.Column("created_by", ID, nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_egress_rule")),
        sa.UniqueConstraint(
            "scheme", "host", "port", "path_prefix", name=op.f("uq_egress_rule_target")
        ),
        *_checks(EGRESS_TABLE, _EGRESS_CHECKS),
    )


def upgrade() -> None:
    _create_installed_tool()
    _create_tool_operation()
    _create_tool_binding()
    _create_tool_binding_operation()
    _create_http_credential()
    _create_egress_rule()


def downgrade() -> None:
    # 索引随表一起删；先删引用方，再删被引用的工具
    op.drop_table(BINDING_OPERATION_TABLE)
    op.drop_table(BINDING_TABLE)
    op.drop_table(OPERATION_TABLE)
    op.drop_table(TOOL_TABLE)
    op.drop_table(CREDENTIAL_TABLE)
    op.drop_table(EGRESS_TABLE)
    op.execute(_DELETE_TOOL_GRANTS_SQL)
