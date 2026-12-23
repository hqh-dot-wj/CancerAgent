"""技能的执行：工作区表 skill_workspace、产出文件表 run_file。

Revision ID: 20261223_0014
Revises: 20261223_0013
Create Date: 2026-12-23 22:00:00

- 设计见 docs/design/store-v1.md 10.1、10.5。表、约束名与 app/toolhub/skill_tables.py、
  app/runtime/tables.py 经命名约定生成的名字一致，全部显式写出；
- 降级只删表。对象存储里的快照和产出文件不删，要的话手工清 runs/ 前缀。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261223_0014"
down_revision = "20261223_0013"
branch_labels = None
depends_on = None

ID = sa.String(64)
NAME = sa.String(512)
MIME_TYPE = sa.String(255)
OBJECT_KEY = sa.String(512)
SHA256 = sa.CHAR(64)
UUID = postgresql.UUID(as_uuid=True)
TIMESTAMP = sa.DateTime(timezone=True)

WORKSPACE_TABLE = "skill_workspace"
FILE_TABLE = "run_file"


def _create_workspace() -> None:
    op.create_table(
        WORKSPACE_TABLE,
        sa.Column("session_key", ID, nullable=False),
        sa.Column("run_id", ID, nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("object_key", OBJECT_KEY, nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("file_count", sa.Integer(), nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.Column("expires_at", TIMESTAMP, nullable=False),
        sa.PrimaryKeyConstraint("session_key", name=op.f("pk_skill_workspace")),
        sa.CheckConstraint("seq >= 1", name=op.f("ck_skill_workspace_seq")),
        sa.CheckConstraint(
            "size >= 0 AND file_count >= 0", name=op.f("ck_skill_workspace_counts")
        ),
    )
    op.create_index("ix_skill_workspace_run", WORKSPACE_TABLE, ["run_id"])
    op.create_index("ix_skill_workspace_expires", WORKSPACE_TABLE, ["expires_at"])


def _create_file() -> None:
    op.create_table(
        FILE_TABLE,
        sa.Column("id", ID, nullable=False),
        sa.Column("run_id", UUID, nullable=False),
        sa.Column("step_id", UUID, nullable=False),
        sa.Column("name", NAME, nullable=False),
        sa.Column("mime_type", MIME_TYPE, nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", SHA256, nullable=False),
        sa.Column("object_key", OBJECT_KEY, nullable=False),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("expires_at", TIMESTAMP, nullable=False),
        sa.Column("purged_at", TIMESTAMP, nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_run_file")),
        sa.CheckConstraint("size >= 0", name=op.f("ck_run_file_size")),
    )
    op.create_index("ix_run_file_run", FILE_TABLE, ["run_id"])
    op.create_index(
        "ix_run_file_expires",
        FILE_TABLE,
        ["expires_at"],
        postgresql_where=sa.text("purged_at IS NULL"),
    )


def upgrade() -> None:
    _create_workspace()
    _create_file()


def downgrade() -> None:
    op.drop_table(FILE_TABLE)
    op.drop_table(WORKSPACE_TABLE)
