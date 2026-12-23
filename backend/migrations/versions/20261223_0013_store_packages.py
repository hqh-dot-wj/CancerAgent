"""从仓库装包：目录与同步状态四张表、已安装版本一张表，installed_tool 收仓库来源，加权限码 tool.install。

Revision ID: 20261223_0013
Revises: 20261223_0012
Create Date: 2026-12-23 20:00:00

- 设计见 docs/design/store-v1.md 6.3、7.1、7.7。表、约束名与 app/toolhub/tables.py、store_tables.py、
  package_tables.py 经命名约定生成的名字一致，全部显式写出；
- installed_tool：type 加 skill，source 加 store；package_id 放宽到 165（命名空间 100 + 斜杠 + 名称 64）；
  原来只管函数工具的 CHECK 改成也管技能，另加一条管仓库来源的；
- tool.install 只补给还带着 tool.manage 的内置管理员角色：管理员自己改过角色的，不替他加；
- 降级：先删从仓库装的工具（连同绑定、授权行；操作、已安装版本随工具删），再删表、改回约束。
  对象存储里的制品不删，要的话手工清 packages/ 前缀。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261223_0013"
down_revision = "20261223_0012"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB()
NOW = sa.text("now()")
ID = sa.String(64)
PACKAGE_ID = sa.String(165)
OLD_PACKAGE_ID = sa.String(128)
VERSION = sa.String(64)
NAME = sa.String(64)
PATH = sa.String(512)
SHA256 = sa.CHAR(64)
TIMESTAMP = sa.DateTime(timezone=True)

TOOL_TABLE = "installed_tool"
STATE_TABLE = "store_sync_state"
METADATA_TABLE = "store_trusted_metadata"
PACKAGE_TABLE = "store_package"
STORE_VERSION_TABLE = "store_package_version"
INSTALLED_TABLE = "tool_package_version"
PACKAGE_ID_INDEX = "uq_installed_tool_package_id"

INSTALL_PERMISSION = "tool.install"

# 迁移编写时的 CHECK 表达式快照（app/toolhub/tables.py、store_tables.py、package_tables.py）
_NO_CONNECTION = (
    "(server_origin IS NULL AND server_url_enc IS NULL "
    "AND server_url_hint IS NULL AND auth_kind = 'none' AND secret_hint IS NULL "
    "AND protocol_version IS NULL AND next_sync_at IS NULL "
    "AND (credential_mode = 'shared' OR (config = '{}'::jsonb AND secret_enc IS NULL)) "
)
# 改写的约束：名字 → (0013 的表达式, 0012 的表达式)
_TOOL_REWRITTEN = {
    "type": ("type IN ('mcp', 'function', 'skill')", "type IN ('mcp', 'function')"),
    "source": ("source IN ('manual', 'store')", "source IN ('manual')"),
    "function_tool": (
        f"type NOT IN ('function', 'skill') OR {_NO_CONNECTION}"
        "AND (source = 'store' OR current_version_id IS NOT NULL "
        "OR required_config = '[]'::jsonb))",
        f"type <> 'function' OR {_NO_CONNECTION}"
        "AND (current_version_id IS NOT NULL OR required_config = '[]'::jsonb))",
    ),
}
_TOOL_ADDED = {
    "store_tool": (
        "CASE source WHEN 'store' THEN type IN ('function', 'skill') AND package_id IS NOT NULL "
        "AND package_version IS NOT NULL AND sha256 IS NOT NULL AND manifest IS NOT NULL "
        "AND current_version_id IS NULL "
        "ELSE type <> 'skill' AND package_id IS NULL AND package_version IS NULL "
        "AND sha256 IS NULL AND manifest IS NULL END"
    ),
}
_STATE_CHECKS = {
    "id": "id = 'default'",
    "last_error_code": (
        "last_error_code IS NULL OR last_error_code IN "
        "('STORE_UNREACHABLE', 'STORE_METADATA_EXPIRED', 'STORE_METADATA_INVALID')"
    ),
    "consecutive_failures": "consecutive_failures >= 0",
}
_METADATA_CHECKS = {
    "role": "role IN ('root', 'timestamp', 'snapshot', 'targets')",
    "version": "version >= 1",
}
_PACKAGE_CHECKS = {"type": "type IN ('function', 'skill')"}
_RISK = "risk IN ('L0', 'L1', 'L2', 'L3')"
_STORE_VERSION_CHECKS = {
    "status": "status IN ('published', 'withdrawn', 'revoked')",
    "risk": f"risk IS NULL OR {_RISK}",
    "revoked_reason": (
        "revoked_reason IS NULL OR revoked_reason IN "
        "('malicious', 'vulnerability', 'policy', 'legal', 'other')"
    ),
    "revoked": "(status = 'revoked') = (revoked_reason IS NOT NULL AND revoked_at IS NOT NULL)",
    "listed": (
        "status = 'revoked' OR (risk IS NOT NULL AND permissions IS NOT NULL "
        "AND permissions_sha256 IS NOT NULL AND platform IS NOT NULL AND target_path IS NOT NULL "
        "AND length IS NOT NULL AND published_at IS NOT NULL)"
    ),
    "runtime": "jsonb_typeof(runtime) = 'array'",
}
_INSTALLED_CHECKS = {
    "status": "status IN ('current', 'retained', 'revoked')",
    "risk": _RISK,
    "size": "size > 0",
}

# 和 app/iam/permissions.py 的内置管理员角色一致；迁移不导入应用代码
_GRANT_SQL = f"""
INSERT INTO role_permission (role_id, permission)
SELECT role_id, '{INSTALL_PERMISSION}' FROM role_permission
WHERE role_id = 'role_admin' AND permission = 'tool.manage'
ON CONFLICT DO NOTHING
"""
_DOWNGRADE_SQL = (
    "DELETE FROM tool_binding WHERE tool_id IN "
    "(SELECT id FROM installed_tool WHERE source = 'store')",
    "DELETE FROM resource_grant WHERE resource_type = 'tool' AND resource_id IN "
    "(SELECT id FROM installed_tool WHERE source = 'store')",
    "DELETE FROM installed_tool WHERE source = 'store'",
    f"DELETE FROM role_permission WHERE permission = '{INSTALL_PERMISSION}'",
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


def _rewrite_tool_checks(*, new: bool) -> None:
    _drop_checks(TOOL_TABLE, list(_TOOL_REWRITTEN))
    _add_checks(
        TOOL_TABLE, {name: pair[0] if new else pair[1] for name, pair in _TOOL_REWRITTEN.items()}
    )


def _create_sync_tables() -> None:
    op.create_table(
        STATE_TABLE,
        sa.Column("id", sa.String(16), nullable=False),
        sa.Column("last_attempt_at", TIMESTAMP, nullable=True),
        sa.Column("last_success_at", TIMESTAMP, nullable=True),
        sa.Column("timestamp_version", sa.Integer(), nullable=True),
        sa.Column("snapshot_version", sa.Integer(), nullable=True),
        sa.Column("targets_version", sa.Integer(), nullable=True),
        sa.Column("expires_at", TIMESTAMP, nullable=True),
        sa.Column("catalog_sha256", SHA256, nullable=True),
        sa.Column("revocations_sha256", SHA256, nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False),
        sa.Column("last_error_code", sa.String(64), nullable=True),
        sa.Column("last_error_message", sa.String(512), nullable=True),
        sa.Column("stale_since", TIMESTAMP, nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_store_sync_state")),
        *_checks(STATE_TABLE, _STATE_CHECKS),
    )
    op.create_table(
        METADATA_TABLE,
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("body", sa.LargeBinary(), nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.PrimaryKeyConstraint("role", name=op.f("pk_store_trusted_metadata")),
        *_checks(METADATA_TABLE, _METADATA_CHECKS),
    )


def _create_catalog_tables() -> None:
    op.create_table(
        PACKAGE_TABLE,
        sa.Column("id", PACKAGE_ID, nullable=False),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("display_name", NAME, nullable=False),
        sa.Column("summary", sa.String(200), nullable=False),
        sa.Column("publisher_name", NAME, nullable=False),
        sa.Column("publisher_display_name", NAME, nullable=False),
        sa.Column("latest_version", VERSION, nullable=True),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_store_package")),
        *_checks(PACKAGE_TABLE, _PACKAGE_CHECKS),
    )
    op.create_index("ix_store_package_updated_at", PACKAGE_TABLE, ["updated_at", "id"])
    op.create_table(
        STORE_VERSION_TABLE,
        sa.Column("package_id", PACKAGE_ID, nullable=False),
        sa.Column("version", VERSION, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("revoked_reason", sa.String(16), nullable=True),
        sa.Column("revoked_note", sa.String(500), nullable=True),
        sa.Column("revoked_at", TIMESTAMP, nullable=True),
        sa.Column("risk", sa.String(8), nullable=True),
        sa.Column("permissions", JSONB, nullable=True),
        sa.Column("permissions_sha256", SHA256, nullable=True),
        sa.Column("platform", sa.String(200), nullable=True),
        sa.Column("runtime", JSONB, nullable=False),
        sa.Column("target_path", PATH, nullable=True),
        sa.Column("length", sa.BigInteger(), nullable=True),
        sa.Column("sha256", SHA256, nullable=False),
        sa.Column("readme_path", PATH, nullable=True),
        sa.Column("icon_path", PATH, nullable=True),
        sa.Column("published_at", TIMESTAMP, nullable=True),
        sa.PrimaryKeyConstraint("package_id", "version", name=op.f("pk_store_package_version")),
        *_checks(STORE_VERSION_TABLE, _STORE_VERSION_CHECKS),
    )


def _create_installed_table() -> None:
    op.create_table(
        INSTALLED_TABLE,
        sa.Column("id", ID, nullable=False),
        sa.Column("tool_id", ID, nullable=False),
        sa.Column("package_id", PACKAGE_ID, nullable=False),
        sa.Column("version", VERSION, nullable=False),
        sa.Column("sha256", SHA256, nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("object_key", PATH, nullable=False),
        sa.Column("manifest", JSONB, nullable=False),
        sa.Column("risk", sa.String(8), nullable=False),
        sa.Column("permissions", JSONB, nullable=False),
        sa.Column("permissions_sha256", SHA256, nullable=False),
        sa.Column("skill", JSONB, nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("installed_by", ID, nullable=False),
        sa.Column("installed_at", TIMESTAMP, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tool_package_version")),
        sa.ForeignKeyConstraint(
            ["tool_id"],
            ["installed_tool.id"],
            name=op.f("fk_tool_package_version_tool_id_installed_tool"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tool_id", "version", name=op.f("uq_tool_package_version_tool_version")),
        *_checks(INSTALLED_TABLE, _INSTALLED_CHECKS),
    )
    op.create_index(
        "uq_tool_package_version_current",
        INSTALLED_TABLE,
        ["tool_id"],
        unique=True,
        postgresql_where=sa.text("status = 'current'"),
    )
    op.create_index("ix_tool_package_version_package", INSTALLED_TABLE, ["package_id", "version"])


def upgrade() -> None:
    op.alter_column(TOOL_TABLE, "package_id", type_=PACKAGE_ID, existing_type=OLD_PACKAGE_ID)
    _rewrite_tool_checks(new=True)
    _add_checks(TOOL_TABLE, _TOOL_ADDED)
    op.create_index(PACKAGE_ID_INDEX, TOOL_TABLE, ["package_id"], unique=True)
    _create_sync_tables()
    _create_catalog_tables()
    _create_installed_table()
    op.execute(_GRANT_SQL)


def downgrade() -> None:
    for statement in _DOWNGRADE_SQL:
        op.execute(statement)
    for table in (
        INSTALLED_TABLE,
        STORE_VERSION_TABLE,
        PACKAGE_TABLE,
        METADATA_TABLE,
        STATE_TABLE,
    ):
        op.drop_table(table)
    op.drop_index(PACKAGE_ID_INDEX, table_name=TOOL_TABLE)
    _drop_checks(TOOL_TABLE, list(_TOOL_ADDED))
    _rewrite_tool_checks(new=False)
    op.alter_column(TOOL_TABLE, "package_id", type_=OLD_PACKAGE_ID, existing_type=PACKAGE_ID)
