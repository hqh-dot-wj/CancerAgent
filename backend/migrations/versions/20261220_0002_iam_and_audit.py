"""IAM 表、审计表扩展、审计只追加触发器与内置角色种子。

Revision ID: 20261220_0002
Revises: 20261219_0001
Create Date: 2026-12-20 10:00:00

- 表、约束、索引名与 app/iam/tables.py、app/core/audit.py 经命名约定生成的名字完全一致，
  全部显式写出（op.f），不依赖运行环境的 target_metadata；
- audit_log 只追加：行级触发器拒绝 UPDATE / DELETE，语句级触发器拒绝 TRUNCATE；
- 内置角色是本迁移编写时的快照，不 import 权限目录：目录以后变了，旧迁移的行为也不能变，
  默认角色的后续调整另写数据迁移。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261220_0002"
down_revision = "20261219_0001"
branch_labels = None
depends_on = None

SUPER_ADMIN_ROLE_ID = "role_super_admin"

# (id, 名称, 说明, 是否系统角色)
SEED_ROLES = (
    (SUPER_ADMIN_ROLE_ID, "超级管理员", "拥有全部权限", True),
    ("role_admin", "管理员", "管理用户、角色、审计和全部资源，不含查看他人资源内容", False),
    ("role_builder", "搭建者", "新建知识库和智能体", False),
    ("role_auditor", "审计员", "查看和导出审计日志", False),
)
# 超级管理员隐含全部权限，不落权限码
SEED_PERMISSIONS = {
    "role_admin": (
        "iam.directory.read",
        "iam.user.read",
        "iam.user.create",
        "iam.user.update",
        "iam.user.disable",
        "iam.user.reset_password",
        "iam.user.delete",
        "iam.group.read",
        "iam.group.manage",
        "iam.role.read",
        "iam.role.manage",
        "iam.role.assign",
        "iam.session.read",
        "iam.session.revoke",
        "iam.grant.everyone",
        "audit.log.read",
        "audit.log.export",
        "knowledge.create",
        "knowledge.manage_any",
        "agent.create",
        "agent.manage_any",
        "tool.read",
        "tool.manage",
        "model.read",
        "model.manage",
    ),
    "role_builder": (
        "iam.directory.read",
        "knowledge.create",
        "agent.create",
        "tool.read",
        "model.read",
    ),
    "role_auditor": ("iam.user.read", "audit.log.read", "audit.log.export"),
}

AUDIT_REJECT_FUNCTION = "audit_log_reject_change"
AUDIT_ROW_TRIGGER = "audit_log_append_only_row"
AUDIT_TRUNCATE_TRIGGER = "audit_log_append_only_truncate"

# 新增列（名称, 类型, 是否可空, 服务端默认值），默认值与 app/core/audit.py 一致
AUDIT_NEW_COLUMNS = (
    ("actor_type", sa.String(16), False, "user"),
    ("actor_name", sa.String(128), True, None),
    ("category", sa.String(32), False, "general"),
    ("outcome", sa.String(16), False, "success"),
    ("error_code", sa.String(64), True, None),
    ("resource_name", sa.String(255), True, None),
    ("user_agent", sa.String(256), True, None),
    ("trace_id", sa.String(32), True, None),
)
# 旧结构里非空、新结构允许为空的列（匿名 / 系统操作人、不针对资源的事件）
AUDIT_RELAXED_COLUMNS = (
    ("actor_id", sa.String(128)),
    ("resource_type", sa.String(64)),
    ("resource_id", sa.String(128)),
)


def _timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def _granted_at() -> sa.Column[object]:
    return sa.Column(
        "granted_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _create_users_and_groups() -> None:
    op.create_table(
        "app_user",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("username", sa.String(64), nullable=False),
        sa.Column("display_name", sa.String(128), nullable=False),
        sa.Column("email", sa.String(255), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=True),
        sa.Column("must_change_password", sa.Boolean(), nullable=False),
        sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_login_count", sa.Integer(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_ip", sa.String(64), nullable=True),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("external_id", sa.String(128), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=True),
        *_timestamps(),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_user")),
        sa.CheckConstraint(
            "status IN ('active', 'disabled')", name=op.f("ck_app_user_status_valid")
        ),
    )
    op.create_index(
        op.f("uq_app_user_username_alive"),
        "app_user",
        ["username"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(op.f("ix_app_user_created_at_id"), "app_user", ["created_at", "id"])
    op.create_index(op.f("ix_app_user_deleted_at"), "app_user", ["deleted_at"])

    op.create_table(
        "user_group",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("parent_id", sa.String(64), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("external_id", sa.String(128), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_group")),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["user_group.id"],
            name=op.f("fk_user_group_parent_id_user_group"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "parent_id",
            "name",
            name=op.f("uq_user_group_parent_name"),
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(op.f("ix_user_group_parent_id"), "user_group", ["parent_id"])

    op.create_table(
        "user_group_closure",
        sa.Column("ancestor_id", sa.String(64), nullable=False),
        sa.Column("descendant_id", sa.String(64), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("ancestor_id", "descendant_id", name=op.f("pk_user_group_closure")),
        sa.ForeignKeyConstraint(
            ["ancestor_id"],
            ["user_group.id"],
            name=op.f("fk_user_group_closure_ancestor_id_user_group"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["descendant_id"],
            ["user_group.id"],
            name=op.f("fk_user_group_closure_descendant_id_user_group"),
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        op.f("ix_user_group_closure_descendant_id"), "user_group_closure", ["descendant_id"]
    )

    op.create_table(
        "user_group_member",
        sa.Column("group_id", sa.String(64), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("group_id", "user_id", name=op.f("pk_user_group_member")),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["user_group.id"],
            name=op.f("fk_user_group_member_group_id_user_group"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_user_group_member_user_id_app_user"),
            ondelete="CASCADE",
        ),
    )
    op.create_index(op.f("ix_user_group_member_user_id"), "user_group_member", ["user_id"])


def _create_roles_and_grants() -> None:
    op.create_table(
        "role",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("description", sa.String(255), nullable=False),
        sa.Column("is_system", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_role")),
        sa.UniqueConstraint("name", name=op.f("uq_role_name")),
    )

    op.create_table(
        "role_permission",
        sa.Column("role_id", sa.String(64), nullable=False),
        sa.Column("permission", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("role_id", "permission", name=op.f("pk_role_permission")),
        sa.ForeignKeyConstraint(
            ["role_id"],
            ["role.id"],
            name=op.f("fk_role_permission_role_id_role"),
            ondelete="CASCADE",
        ),
    )

    op.create_table(
        "role_binding",
        sa.Column("role_id", sa.String(64), nullable=False),
        sa.Column("subject_type", sa.String(16), nullable=False),
        sa.Column("subject_id", sa.String(64), nullable=False),
        sa.Column("granted_by", sa.String(64), nullable=True),
        _granted_at(),
        sa.PrimaryKeyConstraint(
            "role_id", "subject_type", "subject_id", name=op.f("pk_role_binding")
        ),
        sa.ForeignKeyConstraint(
            ["role_id"],
            ["role.id"],
            name=op.f("fk_role_binding_role_id_role"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "subject_type IN ('user', 'group')", name=op.f("ck_role_binding_subject_type_valid")
        ),
        sa.CheckConstraint(
            f"role_id <> '{SUPER_ADMIN_ROLE_ID}' OR subject_type = 'user'",
            name=op.f("ck_role_binding_super_admin_user_only"),
        ),
    )
    op.create_index(op.f("ix_role_binding_subject"), "role_binding", ["subject_type", "subject_id"])

    op.create_table(
        "resource_grant",
        sa.Column("resource_type", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.String(128), nullable=False),
        sa.Column("subject_type", sa.String(16), nullable=False),
        sa.Column("subject_id", sa.String(64), nullable=False),
        sa.Column("level", sa.SmallInteger(), nullable=False),
        sa.Column("granted_by", sa.String(64), nullable=True),
        _granted_at(),
        sa.PrimaryKeyConstraint(
            "resource_type",
            "resource_id",
            "subject_type",
            "subject_id",
            name=op.f("pk_resource_grant"),
        ),
        sa.CheckConstraint("level BETWEEN 1 AND 4", name=op.f("ck_resource_grant_level_range")),
        sa.CheckConstraint(
            "subject_type IN ('user', 'group', 'everyone')",
            name=op.f("ck_resource_grant_subject_type_valid"),
        ),
        sa.CheckConstraint(
            "subject_type <> 'everyone' OR subject_id = '*'",
            name=op.f("ck_resource_grant_everyone_subject_id"),
        ),
    )
    op.create_index(
        op.f("ix_resource_grant_subject"),
        "resource_grant",
        ["subject_type", "subject_id", "resource_type"],
    )


def _extend_audit_log() -> None:
    for name, type_ in AUDIT_RELAXED_COLUMNS:
        op.alter_column("audit_log", name, existing_type=type_, nullable=True)
    for name, type_, nullable, default in AUDIT_NEW_COLUMNS:
        op.add_column(
            "audit_log", sa.Column(name, type_, nullable=nullable, server_default=default)
        )
    # 旧记录都由 record_audit 写入，它按动作名首段归类；补齐类别后旧记录也能按类别筛选
    op.execute(
        "UPDATE audit_log SET category = split_part(action, '.', 1) "
        "WHERE split_part(action, '.', 1) <> ''"
    )
    op.create_index(op.f("ix_audit_log_at_id"), "audit_log", ["at", "id"])
    op.create_index(op.f("ix_audit_log_action_at"), "audit_log", ["action", "at"])


def _make_audit_log_append_only() -> None:
    op.execute(
        f"""
        CREATE FUNCTION {AUDIT_REJECT_FUNCTION}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_log 只允许追加，拒绝 %', TG_OP;
        END;
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER {AUDIT_ROW_TRIGGER} BEFORE UPDATE OR DELETE ON audit_log "
        f"FOR EACH ROW EXECUTE FUNCTION {AUDIT_REJECT_FUNCTION}()"
    )
    op.execute(
        f"CREATE TRIGGER {AUDIT_TRUNCATE_TRIGGER} BEFORE TRUNCATE ON audit_log "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {AUDIT_REJECT_FUNCTION}()"
    )


def _seed_default_roles() -> None:
    role = sa.table(
        "role",
        sa.column("id", sa.String),
        sa.column("name", sa.String),
        sa.column("description", sa.String),
        sa.column("is_system", sa.Boolean),
    )
    role_permission = sa.table(
        "role_permission", sa.column("role_id", sa.String), sa.column("permission", sa.String)
    )
    op.bulk_insert(
        role,
        [
            {"id": role_id, "name": name, "description": description, "is_system": is_system}
            for role_id, name, description, is_system in SEED_ROLES
        ],
    )
    op.bulk_insert(
        role_permission,
        [
            {"role_id": role_id, "permission": code}
            for role_id, codes in SEED_PERMISSIONS.items()
            for code in codes
        ],
    )


def upgrade() -> None:
    _create_users_and_groups()
    _create_roles_and_grants()
    _extend_audit_log()
    _make_audit_log_append_only()
    _seed_default_roles()


def downgrade() -> None:
    op.execute(f"DROP TRIGGER IF EXISTS {AUDIT_TRUNCATE_TRIGGER} ON audit_log")
    op.execute(f"DROP TRIGGER IF EXISTS {AUDIT_ROW_TRIGGER} ON audit_log")
    op.execute(f"DROP FUNCTION IF EXISTS {AUDIT_REJECT_FUNCTION}()")
    op.drop_index(op.f("ix_audit_log_action_at"), table_name="audit_log")
    op.drop_index(op.f("ix_audit_log_at_id"), table_name="audit_log")
    # 旧结构要求非空：匿名 / 系统操作人记成 actor_type，不针对资源的事件记成空串
    op.execute(
        "UPDATE audit_log SET actor_id = COALESCE(actor_id, actor_type), "
        "resource_type = COALESCE(resource_type, ''), resource_id = COALESCE(resource_id, '') "
        "WHERE actor_id IS NULL OR resource_type IS NULL OR resource_id IS NULL"
    )
    for name, *_ in reversed(AUDIT_NEW_COLUMNS):
        op.drop_column("audit_log", name)
    for name, type_ in AUDIT_RELAXED_COLUMNS:
        op.alter_column("audit_log", name, existing_type=type_, nullable=False)

    for table in (
        "resource_grant",
        "role_binding",
        "role_permission",
        "role",
        "user_group_member",
        "user_group_closure",
        "user_group",
        "app_user",
    ):
        op.drop_table(table)
