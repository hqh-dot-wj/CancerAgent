"""计量流水的归属与请求目标，以及用量查询的索引（docs/design/model-hub-v2.md 第 2 节）。

Revision ID: 20261222_0008
Revises: 20261221_0007
Create Date: 2026-12-22 09:00:00

- 加 kb_id、document_id、purpose、requested_target 四列，都可空、无默认值，只改目录不重写表；
  kb_id、document_id 不加外键：模型中心不能依赖知识库；
- provider_id、model_id 改为可空：失败发生在选出候选之前时没有供应商和模型可记；
- 加用量查询的索引：时间范围用 BRIN，其余是（维度, created_at），可空维度用部分索引；
- 降级先删掉 provider_id 或 model_id 为空的失败行，再改回非空；
- 索引名与 app/model_hub/tables.py 里显式写的名字一致。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261222_0008"
down_revision = "20261221_0007"
branch_labels = None
depends_on = None

TABLE = "model_usage_log"

NEW_COLUMNS: tuple[tuple[str, int], ...] = (
    ("kb_id", 64),
    ("document_id", 64),
    ("purpose", 32),
    ("requested_target", 160),
)

# （索引名, 列, 部分索引条件）
DIMENSION_INDEXES: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    ("ix_model_usage_kb_created", ("kb_id", "created_at"), "kb_id IS NOT NULL"),
    ("ix_model_usage_provider_created", ("provider_id", "created_at"), None),
    ("ix_model_usage_cred_created", ("credential_id", "created_at"), "credential_id IS NOT NULL"),
    ("ix_model_usage_user_created", ("user_id", "created_at"), "user_id IS NOT NULL"),
    (
        "ix_model_usage_target_created",
        ("requested_target", "created_at"),
        "requested_target IS NOT NULL",
    ),
)
BRIN_INDEX = "ix_model_usage_created_brin"


def upgrade() -> None:
    for name, length in NEW_COLUMNS:
        op.add_column(TABLE, sa.Column(name, sa.String(length), nullable=True))
    op.alter_column(TABLE, "provider_id", existing_type=sa.String(64), nullable=True)
    op.alter_column(TABLE, "model_id", existing_type=sa.String(64), nullable=True)
    op.create_index(BRIN_INDEX, TABLE, ["created_at"], postgresql_using="brin")
    for name, columns, where in DIMENSION_INDEXES:
        op.create_index(
            name,
            TABLE,
            list(columns),
            postgresql_where=sa.text(where) if where is not None else None,
        )


def downgrade() -> None:
    for name, _columns, _where in reversed(DIMENSION_INDEXES):
        op.drop_index(name, table_name=TABLE)
    op.drop_index(BRIN_INDEX, table_name=TABLE)
    op.execute("DELETE FROM model_usage_log WHERE provider_id IS NULL OR model_id IS NULL")
    op.alter_column(TABLE, "model_id", existing_type=sa.String(64), nullable=False)
    op.alter_column(TABLE, "provider_id", existing_type=sa.String(64), nullable=False)
    for name, _length in reversed(NEW_COLUMNS):
        op.drop_column(TABLE, name)
