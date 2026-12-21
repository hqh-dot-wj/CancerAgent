"""知识库 v2：文档来源/标签/有效期、段落启停、术语同义词与待优化问题回流池。

Revision ID: 20261221_0007
Revises: 20261221_0006
Create Date: 2026-12-21 21:20:00

- 设计见 docs/design/knowledge-v2.md 第 1 节；
- 非空新列先带临时 server_default 回填老数据，随后去掉服务端默认值，与 ORM 元数据一致；
- 表、约束、索引名与 app/knowledge/tables.py 经命名约定生成的名字逐字一致。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261221_0007"
down_revision = "20261221_0006"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")
EMPTY_TEXT_ARRAY = sa.text("'{}'::varchar[]")

DOCUMENT_TABLE = "kb_document"
PARAGRAPH_TABLE = "kb_paragraph"
TERM_TABLE = "kb_term"
MISSED_TABLE = "kb_missed_query"


def upgrade() -> None:
    _upgrade_document()
    _upgrade_paragraph()
    _upgrade_term()
    _create_missed_query()


def downgrade() -> None:
    op.drop_table(MISSED_TABLE)
    op.drop_column(TERM_TABLE, "synonyms")
    op.drop_column(PARAGRAPH_TABLE, "enabled")
    op.drop_index("ix_kb_document_tags", table_name=DOCUMENT_TABLE)
    op.drop_constraint(op.f("ck_kb_document_source_type"), DOCUMENT_TABLE, type_="check")
    op.drop_column(DOCUMENT_TABLE, "expires_at")
    op.drop_column(DOCUMENT_TABLE, "tags")
    op.drop_column(DOCUMENT_TABLE, "source_url")
    op.drop_column(DOCUMENT_TABLE, "source_type")


def _upgrade_document() -> None:
    op.add_column(
        DOCUMENT_TABLE,
        sa.Column("source_type", sa.String(16), nullable=False, server_default="file"),
    )
    op.add_column(DOCUMENT_TABLE, sa.Column("source_url", sa.String(2048), nullable=True))
    op.add_column(
        DOCUMENT_TABLE,
        sa.Column(
            "tags",
            postgresql.ARRAY(sa.String(64)),
            nullable=False,
            server_default=EMPTY_TEXT_ARRAY,
        ),
    )
    op.add_column(
        DOCUMENT_TABLE, sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.alter_column(DOCUMENT_TABLE, "source_type", server_default=None)
    op.alter_column(DOCUMENT_TABLE, "tags", server_default=None)
    op.create_check_constraint(
        op.f("ck_kb_document_source_type"),
        DOCUMENT_TABLE,
        "source_type IN ('file', 'faq', 'web')",
    )
    op.create_index("ix_kb_document_tags", DOCUMENT_TABLE, ["tags"], postgresql_using="gin")


def _upgrade_paragraph() -> None:
    op.add_column(
        PARAGRAPH_TABLE,
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.alter_column(PARAGRAPH_TABLE, "enabled", server_default=None)


def _upgrade_term() -> None:
    op.add_column(
        TERM_TABLE,
        sa.Column(
            "synonyms",
            postgresql.ARRAY(sa.String(64)),
            nullable=False,
            server_default=EMPTY_TEXT_ARRAY,
        ),
    )
    op.alter_column(TERM_TABLE, "synonyms", server_default=None)


def _create_missed_query() -> None:
    op.create_table(
        MISSED_TABLE,
        sa.Column("id", UUID, nullable=False),
        sa.Column("kb_id", UUID, nullable=False),
        sa.Column("query_norm", sa.String(500), nullable=False),
        sa.Column("query_text", sa.String(500), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("hit_count", sa.Integer(), nullable=False),
        sa.Column("top_score", sa.Float(), nullable=True),
        sa.Column("occurrences", sa.Integer(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_missed_query")),
        sa.ForeignKeyConstraint(
            ["kb_id"],
            ["knowledge_base.id"],
            name=op.f("fk_kb_missed_query_kb_id_knowledge_base"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "source IN ('runtime', 'hit_test')", name=op.f("ck_kb_missed_query_source")
        ),
        sa.CheckConstraint(
            "status IN ('open', 'resolved', 'ignored')",
            name=op.f("ck_kb_missed_query_status"),
        ),
    )
    op.create_index(
        "uq_kb_missed_query_open",
        MISSED_TABLE,
        ["kb_id", "query_norm"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
    )
    op.create_index(
        "ix_kb_missed_query_kb_status_seen",
        MISSED_TABLE,
        ["kb_id", "status", sa.text("last_seen_at DESC")],
    )
