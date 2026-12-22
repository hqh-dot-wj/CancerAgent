"""智能体与运行的表：agent、agent_version、run、run_step；版本禁止更新；模型的全员使用授权。

Revision ID: 20261222_0010
Revises: 20261222_0009
Create Date: 2026-12-22 20:00:00

- 设计见 docs/design/agent-v1.md 第 11、18.3 节。表、约束、索引名与 app/agent/tables.py、
  app/runtime/tables.py 经命名约定生成的名字一致，全部显式写出；
- agent.current_version_id 和 agent_version.agent_id 互相引用：先建两张表，再给
  current_version_id 补外键（ORM 里是 use_alter）。这个外键延迟到提交时检查，同一事务里
  新建版本、改指针不用管语句的先后；
- agent_version 只能插入和删除：行级 BEFORE UPDATE 触发器拒绝一切更新；
- 给已有的模型（model）和路由（model_route）补全员「使用」授权：resource_type = 'model'，
  level = 2。已有这条授权的跳过（ON CONFLICT DO NOTHING），重复升级也不会出错；
- 降级删掉四张表、触发器和函数，补的授权行不删：分不清哪些是迁移补的、哪些是管理员后来授的。
  降级后模型照旧可用，只是授权页签里多了一条全员。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261222_0010"
down_revision = "20261222_0009"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()
NOW = sa.text("now()")
HASH_LENGTH = 64

AGENT_TABLE = "agent"
VERSION_TABLE = "agent_version"
RUN_TABLE = "run"
STEP_TABLE = "run_step"
CURRENT_VERSION_FK = "fk_agent_current_version_id_agent_version"
VERSION_REJECT_FUNCTION = "agent_version_reject_update"
VERSION_TRIGGER = "agent_version_immutable"
VERSION_IMMUTABLE_MESSAGE = "agent_version 发布后不可修改"

# 和 app/iam/permissions.py 的 ResourceType.MODEL、Level.USE、EVERYONE 一致；迁移不导入应用代码
_GRANT_MODELS_TO_EVERYONE_SQL = """
INSERT INTO resource_grant (resource_type, resource_id, subject_type, subject_id, level)
SELECT 'model', id, 'everyone', '*', 2 FROM model
UNION ALL
SELECT 'model', id, 'everyone', '*', 2 FROM model_route
ON CONFLICT DO NOTHING
"""

# 迁移编写时的枚举快照（app/agent/enums.py、app/runtime/enums.py）
_KINDS = "'chat', 'task'"
_RUN_STATUSES = "'queued', 'running', 'paused', 'succeeded', 'failed', 'cancelled', 'interrupted'"
_STEP_STATUSES = "'running', 'succeeded', 'failed', 'skipped', 'paused', 'cancelled'"
_DEBUG_MODES = "'full', 'single_node', 'from_node'"
_FORMAL_RUN_FIELDS = (
    "debug OR (agent_version_id IS NOT NULL AND debug_session_id IS NULL "
    "AND debug_mode IS NULL AND debug_node_id IS NULL AND base_run_id IS NULL)"
)


def _create_agent() -> None:
    op.create_table(
        AGENT_TABLE,
        sa.Column("id", UUID, nullable=False),
        sa.Column("name", sa.String(50), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("draft", JSONB, nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=False),
        sa.Column("draft_hash", sa.CHAR(HASH_LENGTH), nullable=False),
        sa.Column("draft_updated_by", sa.String(64), nullable=False),
        sa.Column("draft_updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_version_id", UUID, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent")),
        sa.CheckConstraint(f"kind IN ({_KINDS})", name=op.f("ck_agent_kind")),
        sa.CheckConstraint("status IN ('active', 'deleted')", name=op.f("ck_agent_status")),
        sa.CheckConstraint("draft_revision >= 1", name=op.f("ck_agent_draft_revision")),
    )
    op.create_index("ix_agent_owner_id", AGENT_TABLE, ["owner_id"])
    op.create_index(
        "ix_agent_status_updated", AGENT_TABLE, ["status", sa.text("updated_at DESC"), "id"]
    )


def _create_agent_version() -> None:
    op.create_table(
        VERSION_TABLE,
        sa.Column("id", UUID, nullable=False),
        sa.Column("agent_id", UUID, nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot", JSONB, nullable=False),
        sa.Column("graph_hash", sa.CHAR(HASH_LENGTH), nullable=False),
        sa.Column("note", sa.String(200), nullable=False),
        sa.Column("published_by", sa.String(64), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_version")),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["agent.id"],
            name=op.f("fk_agent_version_agent_id_agent"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_agent_version_version")),
    )
    op.create_index(
        "uq_agent_version_agent_version", VERSION_TABLE, ["agent_id", "version"], unique=True
    )
    op.create_foreign_key(
        op.f(CURRENT_VERSION_FK),
        AGENT_TABLE,
        VERSION_TABLE,
        ["current_version_id"],
        ["id"],
        deferrable=True,
        initially="DEFERRED",
    )


def _create_run() -> None:
    op.create_table(
        RUN_TABLE,
        sa.Column("id", UUID, nullable=False),
        sa.Column("agent_id", UUID, nullable=False),
        sa.Column("agent_version_id", UUID, nullable=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("debug", sa.Boolean(), nullable=False),
        sa.Column("debug_session_id", UUID, nullable=True),
        sa.Column("parent_run_id", UUID, nullable=True),
        sa.Column("conversation_id", UUID, nullable=True),
        sa.Column("message_id", UUID, nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("inputs", JSONB, nullable=False),
        sa.Column("answer", sa.Text(), nullable=True),
        sa.Column("outputs", JSONB, nullable=True),
        sa.Column("state", JSONB, nullable=False),
        sa.Column("usage", JSONB, nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("error_node_id", sa.String(64), nullable=True),
        sa.Column("pending_deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("debug_mode", sa.String(16), nullable=True),
        sa.Column("debug_node_id", sa.String(64), nullable=True),
        sa.Column("base_run_id", UUID, nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_run")),
        sa.ForeignKeyConstraint(["agent_id"], ["agent.id"], name=op.f("fk_run_agent_id_agent")),
        sa.ForeignKeyConstraint(
            ["agent_version_id"],
            ["agent_version.id"],
            name=op.f("fk_run_agent_version_id_agent_version"),
        ),
        sa.CheckConstraint(f"kind IN ({_KINDS})", name=op.f("ck_run_kind")),
        sa.CheckConstraint(f"status IN ({_RUN_STATUSES})", name=op.f("ck_run_status")),
        sa.CheckConstraint(f"debug_mode IN ({_DEBUG_MODES})", name=op.f("ck_run_debug_mode")),
        sa.CheckConstraint(_FORMAL_RUN_FIELDS, name=op.f("ck_run_debug_fields")),
        sa.CheckConstraint(
            "status <> 'running' OR heartbeat_at IS NOT NULL",
            name=op.f("ck_run_running_heartbeat"),
        ),
    )
    op.create_index("ix_run_agent_created", RUN_TABLE, ["agent_id", sa.text("created_at DESC")])
    op.create_index(
        "ix_run_creator_session_created",
        RUN_TABLE,
        ["created_by", "debug_session_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_run_heartbeat_running",
        RUN_TABLE,
        ["heartbeat_at"],
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "ix_run_pending_deadline_paused",
        RUN_TABLE,
        ["pending_deadline_at"],
        postgresql_where=sa.text("status = 'paused'"),
    )


def _create_run_step() -> None:
    op.create_table(
        STEP_TABLE,
        sa.Column("id", UUID, nullable=False),
        sa.Column("run_id", UUID, nullable=False),
        sa.Column("node_id", sa.String(64), nullable=False),
        sa.Column("node_type", sa.String(64), nullable=False),
        sa.Column("parent_step_id", UUID, nullable=True),
        sa.Column("iteration_index", sa.Integer(), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("input", JSONB, nullable=True),
        sa.Column("output", JSONB, nullable=True),
        sa.Column("detail", JSONB, nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("usage", JSONB, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_run_step")),
        sa.ForeignKeyConstraint(
            ["run_id"], ["run.id"], name=op.f("fk_run_step_run_id_run"), ondelete="CASCADE"
        ),
        sa.CheckConstraint(f"status IN ({_STEP_STATUSES})", name=op.f("ck_run_step_status")),
        sa.CheckConstraint("attempt >= 1", name=op.f("ck_run_step_attempt")),
        sa.CheckConstraint("iteration_index >= 0", name=op.f("ck_run_step_iteration_index")),
    )
    op.create_index("ix_run_step_run_started", STEP_TABLE, ["run_id", "started_at"])


def _make_agent_version_immutable() -> None:
    op.execute(
        f"""
        CREATE FUNCTION {VERSION_REJECT_FUNCTION}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '{VERSION_IMMUTABLE_MESSAGE}，拒绝 %', TG_OP;
        END;
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER {VERSION_TRIGGER} BEFORE UPDATE ON {VERSION_TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION {VERSION_REJECT_FUNCTION}()"
    )


def upgrade() -> None:
    _create_agent()
    _create_agent_version()
    _create_run()
    _create_run_step()
    _make_agent_version_immutable()
    op.execute(_GRANT_MODELS_TO_EVERYONE_SQL)


def downgrade() -> None:
    op.drop_table(STEP_TABLE)
    op.drop_table(RUN_TABLE)
    op.drop_constraint(op.f(CURRENT_VERSION_FK), AGENT_TABLE, type_="foreignkey")
    # 触发器随表一起删掉，函数要单独删
    op.drop_table(VERSION_TABLE)
    op.execute(f"DROP FUNCTION IF EXISTS {VERSION_REJECT_FUNCTION}()")
    op.drop_table(AGENT_TABLE)
