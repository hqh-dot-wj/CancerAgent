"""函数工具：installed_tool、tool_binding 加列，新建 tool_function_draft、tool_function_version。

Revision ID: 20261223_0012
Revises: 20261222_0011
Create Date: 2026-12-23 10:00:00

- 设计见 docs/design/executor-v1.md 10.1。表、约束名与 app/toolhub/tables.py、function_tables.py
  经命名约定生成的名字一致，全部显式写出；
- 新加的 NOT NULL 列先带默认值补齐已有的行，再去掉默认值：和 ORM 一致，默认值由 ORM 给；
- installed_tool 上按 type 分开写的 CHECK（type 的取值、MCP 的凭据、提示成对、per_binding）
  先删掉 0011 的，再按新表达式建；
- 降级：先删函数工具的绑定（绑定的操作随绑定删）、授权行和工具本身（草稿、版本、操作随工具删），
  再删两张表和新列，约束改回 0011 的写法。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261223_0012"
down_revision = "20261222_0011"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB()
NOW = sa.text("now()")
ID = sa.String(64)
EMPTY_OBJECT = sa.text("'{}'::jsonb")
EMPTY_ARRAY = sa.text("'[]'::jsonb")

TOOL_TABLE = "installed_tool"
BINDING_TABLE = "tool_binding"
DRAFT_TABLE = "tool_function_draft"
VERSION_TABLE = "tool_function_version"

# 迁移编写时的 CHECK 表达式快照（app/toolhub/tables.py、function_tables.py）
_HINT_PAIR = (
    "(secret_enc IS NULL) = (secret_hint IS NULL AND secret_hints = '{}'::jsonb) "
    "AND (secret_hint IS NULL OR secret_hints = '{}'::jsonb)"
)
_OLD_HINT_PAIR = "(secret_enc IS NULL) = (secret_hint IS NULL)"

# 改写的约束：名字 → (0012 的表达式, 0011 的表达式)
_TOOL_REWRITTEN = {
    "type": ("type IN ('mcp', 'function')", "type IN ('mcp')"),
    "secret": (
        "type <> 'mcp' OR (auth_kind = 'none') = (secret_enc IS NULL)",
        "(auth_kind = 'none') = (secret_enc IS NULL)",
    ),
    "secret_hint": (_HINT_PAIR, _OLD_HINT_PAIR),
    "credential_mode_auth": (
        "type <> 'mcp' OR credential_mode = 'shared' OR auth_kind <> 'none'",
        "credential_mode = 'shared' OR auth_kind <> 'none'",
    ),
}
_BINDING_REWRITTEN = {"secret_hint": (_HINT_PAIR, _OLD_HINT_PAIR)}
_TOOL_ADDED = {
    "mcp_function_columns": (
        "type <> 'mcp' OR (config = '{}'::jsonb AND current_version_id IS NULL "
        "AND required_config = '[]'::jsonb)"
    ),
    "function_tool": (
        "type <> 'function' OR (server_origin IS NULL AND server_url_enc IS NULL "
        "AND server_url_hint IS NULL AND auth_kind = 'none' AND secret_hint IS NULL "
        "AND protocol_version IS NULL AND next_sync_at IS NULL "
        "AND (credential_mode = 'shared' OR (config = '{}'::jsonb AND secret_enc IS NULL)) "
        "AND (current_version_id IS NOT NULL OR required_config = '[]'::jsonb))"
    ),
    "config": "jsonb_typeof(config) = 'object'",
    "secret_hints": "jsonb_typeof(secret_hints) = 'object'",
    "required_config": "jsonb_typeof(required_config) = 'array'",
}
_BINDING_ADDED = {"secret_hints": "jsonb_typeof(secret_hints) = 'object'"}
_FUNCTION_CHECKS = {
    "operation": "operation ~ '^[a-z][a-z0-9_]{0,63}$'",
    "source": "octet_length(source) <= 262144",
    "input_schema": "jsonb_typeof(input_schema) = 'object'",
    "output_schema": "output_schema IS NULL OR jsonb_typeof(output_schema) = 'object'",
    "config_schema": "jsonb_typeof(config_schema) = 'object'",
    "allowed_domains": (
        "CASE WHEN jsonb_typeof(allowed_domains) <> 'array' THEN false "
        "ELSE jsonb_array_length(allowed_domains) <= 20 END"
    ),
    "memory_mb": "memory_mb IN (256, 512, 1024)",
}
_VERSION_CHECKS = {
    "number": "number >= 1",
    "sha256": "source_sha256 ~ '^[0-9a-f]{64}$'",
    "analysis": "jsonb_typeof(analysis) = 'object'",
}

# 和 app/iam/permissions.py 的 ResourceType.TOOL 一致；迁移不导入应用代码
_DOWNGRADE_SQL = (
    "DELETE FROM tool_binding WHERE tool_id IN "
    "(SELECT id FROM installed_tool WHERE type = 'function')",
    "DELETE FROM resource_grant WHERE resource_type = 'tool' AND resource_id IN "
    "(SELECT id FROM installed_tool WHERE type = 'function')",
    "DELETE FROM installed_tool WHERE type = 'function'",
)


def _checks(table: str, checks: dict[str, str]) -> list[sa.CheckConstraint]:
    return [
        sa.CheckConstraint(expression, name=op.f(f"ck_{table}_{name}"))
        for name, expression in checks.items()
    ]


def _add_checks(table: str, checks: dict[str, str]) -> None:
    for name, expression in checks.items():
        op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, expression)


def _drop_checks(table: str, names: list[str]) -> None:
    for name in names:
        op.drop_constraint(op.f(f"ck_{table}_{name}"), table, type_="check")


def _rewrite_checks(table: str, rewritten: dict[str, tuple[str, str]], *, new: bool) -> None:
    _drop_checks(table, list(rewritten))
    _add_checks(table, {name: pair[0] if new else pair[1] for name, pair in rewritten.items()})


def _add_json_column(table: str, name: str, default: sa.TextClause) -> None:
    """NOT NULL 的 jsonb 列：先带默认值补齐已有的行，再去掉默认值。"""
    op.add_column(table, sa.Column(name, JSONB, nullable=False, server_default=default))
    op.alter_column(table, name, server_default=None)


def _function_columns() -> list[sa.Column[object]]:
    """草稿和版本共有的列（function_tables.py 的 _FunctionColumns）。"""
    return [
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("description", sa.String(1024), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("input_schema", JSONB, nullable=False),
        sa.Column("output_schema", JSONB, nullable=True),
        sa.Column("config_schema", JSONB, nullable=False),
        sa.Column("allowed_domains", JSONB, nullable=False),
        sa.Column("memory_mb", sa.Integer(), nullable=False),
        sa.Column("side_effect", sa.Boolean(), nullable=False),
    ]


def _tool_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tool_id"],
        ["installed_tool.id"],
        name=op.f(f"fk_{table}_tool_id_installed_tool"),
        ondelete="CASCADE",
    )


def _create_draft() -> None:
    op.create_table(
        DRAFT_TABLE,
        sa.Column("tool_id", ID, nullable=False),
        *_function_columns(),
        sa.Column("updated_by", ID, nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("tool_id", name=op.f("pk_tool_function_draft")),
        _tool_fk(DRAFT_TABLE),
        *_checks(DRAFT_TABLE, _FUNCTION_CHECKS),
    )


def _create_version() -> None:
    op.create_table(
        VERSION_TABLE,
        sa.Column("id", ID, nullable=False),
        sa.Column("tool_id", ID, nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        *_function_columns(),
        sa.Column("source_sha256", sa.CHAR(64), nullable=False),
        sa.Column("analysis", JSONB, nullable=False),
        sa.Column("note", sa.String(200), nullable=True),
        sa.Column("created_by", ID, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tool_function_version")),
        _tool_fk(VERSION_TABLE),
        sa.UniqueConstraint("tool_id", "number", name=op.f("uq_tool_function_version_tool_number")),
        *_checks(VERSION_TABLE, {**_VERSION_CHECKS, **_FUNCTION_CHECKS}),
    )


def upgrade() -> None:
    _add_json_column(TOOL_TABLE, "config", EMPTY_OBJECT)
    _add_json_column(TOOL_TABLE, "secret_hints", EMPTY_OBJECT)
    op.add_column(TOOL_TABLE, sa.Column("current_version_id", ID, nullable=True))
    _add_json_column(TOOL_TABLE, "required_config", EMPTY_ARRAY)
    _add_json_column(BINDING_TABLE, "secret_hints", EMPTY_OBJECT)
    _rewrite_checks(TOOL_TABLE, _TOOL_REWRITTEN, new=True)
    _rewrite_checks(BINDING_TABLE, _BINDING_REWRITTEN, new=True)
    _add_checks(TOOL_TABLE, _TOOL_ADDED)
    _add_checks(BINDING_TABLE, _BINDING_ADDED)
    _create_draft()
    _create_version()


def downgrade() -> None:
    for statement in _DOWNGRADE_SQL:
        op.execute(statement)
    op.drop_table(VERSION_TABLE)
    op.drop_table(DRAFT_TABLE)
    _drop_checks(BINDING_TABLE, list(_BINDING_ADDED))
    _drop_checks(TOOL_TABLE, list(_TOOL_ADDED))
    _rewrite_checks(BINDING_TABLE, _BINDING_REWRITTEN, new=False)
    _rewrite_checks(TOOL_TABLE, _TOOL_REWRITTEN, new=False)
    op.drop_column(BINDING_TABLE, "secret_hints")
    for column in ("required_config", "current_version_id", "secret_hints", "config"):
        op.drop_column(TOOL_TABLE, column)
