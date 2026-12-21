"""计量流水幂等键：同一个上游作业的完成计量只记一次。

Revision ID: 20261221_0004
Revises: 20261221_0003
Create Date: 2026-12-21 16:00:00

- 文档解析作业轮询到终态后、句柄落库前进程崩溃，拿旧句柄再轮询会再记一次计量；
  写入时带幂等键并 ON CONFLICT DO NOTHING，重复的那次不落库；
- 部分唯一索引只覆盖非空键：普通调用不带键，不进索引，存量行不受影响；
- 索引名与 app/model_hub/tables.py 里显式写的名字一致。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261221_0004"
down_revision = "20261221_0003"
branch_labels = None
depends_on = None

TABLE = "model_usage_log"
INDEX = "uq_model_usage_log_idempotency_key"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("idempotency_key", sa.String(128), nullable=True))
    op.create_index(
        INDEX,
        TABLE,
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_column(TABLE, "idempotency_key")
