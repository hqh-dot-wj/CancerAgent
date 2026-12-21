"""评测作业表 kb_eval_run：评测接口改成异步作业，由 worker 凭租约执行。

Revision ID: 20261221_0005
Revises: 20261221_0004
Create Date: 2026-12-21 18:00:00

- 部分唯一索引 (kb_id) WHERE status IN ('queued','running')：一个库同时只有一个未结束的评测；
- 知识库删除时作业随之级联删除；
- 表、约束、索引名与 app/knowledge/tables.py 经命名约定生成的名字一致，全部显式写出。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261221_0005"
down_revision = "20261221_0004"
branch_labels = None
depends_on = None

TABLE = "kb_eval_run"
UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", UUID, nullable=False),
        sa.Column("kb_id", UUID, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("options", postgresql.JSONB(), nullable=True),
        sa.Column("requested_by", sa.String(64), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_token", UUID, nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("report", postgresql.JSONB(), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_eval_run")),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name=op.f("ck_kb_eval_run_status"),
        ),
        sa.ForeignKeyConstraint(
            ["kb_id"],
            ["knowledge_base.id"],
            name=op.f("fk_kb_eval_run_kb_id_knowledge_base"),
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "uq_kb_eval_run_kb_active",
        TABLE,
        ["kb_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_index("ix_kb_eval_run_kb_created", TABLE, ["kb_id", sa.text("created_at DESC")])


def downgrade() -> None:
    op.drop_table(TABLE)
