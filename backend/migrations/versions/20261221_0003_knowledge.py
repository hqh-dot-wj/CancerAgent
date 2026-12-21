"""知识库表：知识库、文档、段落、分块、按空间分区的向量父表、换模型迁移、术语、评测集。

Revision ID: 20261221_0003
Revises: 20261220_0002
Create Date: 2026-12-21 10:00:00

- 表、约束、索引名与 app/knowledge/tables.py 经命名约定生成的名字一致，全部显式写出；
- kb_chunk_vector 只建父表，各向量空间的分区与 HNSW 索引由应用在用到时创建
  （app/knowledge/vectors/layout.py）；downgrade 删父表时分区一并删除；
- btree_gin 让 uuid 与 tsvector 进同一个 GIN 索引（按库过滤 + 全文匹配一次完成）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision = "20261221_0003"
down_revision = "20261220_0002"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")


def _timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
    ]


def _create_knowledge_base() -> None:
    op.create_table(
        "knowledge_base",
        sa.Column("id", UUID, nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.String(512), nullable=True),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("space_id", sa.Integer(), nullable=False),
        sa.Column("pending_space_id", sa.Integer(), nullable=True),
        sa.Column("previous_space_id", sa.Integer(), nullable=True),
        sa.Column("parse_mode", sa.String(8), nullable=False),
        sa.Column("allow_external_parse", sa.Boolean(), nullable=False),
        sa.Column("ocr_model_or_route", sa.String(128), nullable=True),
        sa.Column("rerank_model_or_route", sa.String(128), nullable=True),
        sa.Column("chunk_policy", postgresql.JSONB(), nullable=False),
        sa.Column("retrieval_defaults", postgresql.JSONB(), nullable=False),
        sa.Column("access_controlled", sa.Boolean(), nullable=False),
        sa.Column("term_version", sa.Integer(), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("document_count", sa.Integer(), nullable=False),
        sa.Column("last_eval", postgresql.JSONB(), nullable=True),
        *_timestamps(),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_base")),
        sa.CheckConstraint(
            "status IN ('active', 'deleting')", name=op.f("ck_knowledge_base_status")
        ),
        sa.CheckConstraint(
            "parse_mode IN ('auto', 'local', 'ocr')", name=op.f("ck_knowledge_base_parse_mode")
        ),
        sa.CheckConstraint(
            "pending_space_id IS NULL OR pending_space_id <> space_id",
            name=op.f("ck_knowledge_base_pending_space"),
        ),
        sa.CheckConstraint(
            "previous_space_id IS NULL OR previous_space_id <> space_id",
            name=op.f("ck_knowledge_base_previous_space"),
        ),
        sa.CheckConstraint(
            "pending_space_id IS NULL OR previous_space_id IS NULL "
            "OR pending_space_id <> previous_space_id",
            name=op.f("ck_knowledge_base_pending_previous"),
        ),
    )
    op.create_index("ix_knowledge_base_owner_id", "knowledge_base", ["owner_id"])


def _create_document() -> None:
    op.create_table(
        "kb_document",
        sa.Column("id", UUID, nullable=False),
        sa.Column("kb_id", UUID, nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(16), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("active_version", sa.Integer(), nullable=False),
        sa.Column("build_version", sa.Integer(), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("parse_report", postgresql.JSONB(), nullable=False),
        sa.Column("ocr_jobs", postgresql.JSONB(), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_detail", sa.String(1024), nullable=True),
        sa.Column("lease_token", UUID, nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("uploaded_by", sa.String(64), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_document")),
        sa.ForeignKeyConstraint(
            ["kb_id"],
            ["knowledge_base.id"],
            name=op.f("fk_kb_document_kb_id_knowledge_base"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('uploading', 'processing', 'ready', 'failed', 'deleting')",
            name=op.f("ck_kb_document_status"),
        ),
        sa.CheckConstraint(
            "stage IS NULL OR stage IN ('parse', 'ocr', 'chunk', 'embed')",
            name=op.f("ck_kb_document_stage"),
        ),
    )
    op.create_index(
        "uq_kb_document_kb_sha256_alive",
        "kb_document",
        ["kb_id", "sha256"],
        unique=True,
        postgresql_where=sa.text("status <> 'deleting'"),
    )
    op.create_index(
        "ix_kb_document_kb_created", "kb_document", ["kb_id", sa.text("created_at DESC")]
    )
    op.create_index(
        "ix_kb_document_reconcile",
        "kb_document",
        ["status", "lease_until"],
        postgresql_where=sa.text("status IN ('uploading', 'processing', 'deleting')"),
    )


def _create_paragraph_and_chunk() -> None:
    op.create_table(
        "kb_paragraph",
        sa.Column("id", UUID, nullable=False),
        sa.Column("kb_id", UUID, nullable=False),
        sa.Column("document_id", UUID, nullable=False),
        sa.Column("doc_version", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title_path", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_sha", sa.String(64), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_paragraph")),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["kb_document.id"],
            name=op.f("fk_kb_paragraph_document_id_kb_document"),
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_kb_paragraph_doc_version", "kb_paragraph", ["document_id", "doc_version", "position"]
    )
    op.create_index("ix_kb_paragraph_kb_sha", "kb_paragraph", ["kb_id", "content_sha"])
    op.create_table(
        "kb_chunk",
        sa.Column("id", UUID, nullable=False),
        sa.Column("kb_id", UUID, nullable=False),
        sa.Column("document_id", UUID, nullable=False),
        sa.Column("paragraph_id", UUID, nullable=False),
        sa.Column("doc_version", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("source_type", sa.SmallInteger(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_sha", sa.String(64), nullable=False),
        sa.Column("tsv", postgresql.TSVECTOR(), nullable=False),
        sa.Column("analyzer_version", sa.SmallInteger(), nullable=False),
        sa.Column("term_version", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_chunk")),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["kb_document.id"],
            name=op.f("fk_kb_chunk_document_id_kb_document"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["paragraph_id"],
            ["kb_paragraph.id"],
            name=op.f("fk_kb_chunk_paragraph_id_kb_paragraph"),
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_kb_chunk_kb_tsv",
        "kb_chunk",
        ["kb_id", "tsv"],
        postgresql_using="gin",
        postgresql_where=sa.text("enabled"),
    )
    op.create_index("ix_kb_chunk_doc_version", "kb_chunk", ["document_id", "doc_version"])
    op.create_index("ix_kb_chunk_kb_id_id", "kb_chunk", ["kb_id", "id"])
    op.create_index("ix_kb_chunk_paragraph_id", "kb_chunk", ["paragraph_id"])


def _create_chunk_vector() -> None:
    op.create_table(
        "kb_chunk_vector",
        sa.Column("chunk_id", UUID, nullable=False),
        sa.Column("space_id", sa.Integer(), nullable=False),
        sa.Column("kb_id", UUID, nullable=False),
        sa.Column("document_id", UUID, nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("content_sha", sa.String(64), nullable=False),
        sa.Column("embedding", Vector(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("chunk_id", "space_id", name=op.f("pk_kb_chunk_vector")),
        sa.ForeignKeyConstraint(
            ["chunk_id"],
            ["kb_chunk.id"],
            name=op.f("fk_kb_chunk_vector_chunk_id_kb_chunk"),
            ondelete="CASCADE",
        ),
        postgresql_partition_by="LIST (space_id)",
    )


def _create_migration_term_eval() -> None:
    op.create_table(
        "kb_space_migration",
        sa.Column("id", UUID, nullable=False),
        sa.Column("kb_id", UUID, nullable=False),
        sa.Column("from_space_id", sa.Integer(), nullable=False),
        sa.Column("to_space_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("auto_switch", sa.Boolean(), nullable=False),
        sa.Column("cursor_chunk_id", UUID, nullable=True),
        sa.Column("sweep_round", sa.Integer(), nullable=False),
        sa.Column("total_chunks", sa.Integer(), nullable=False),
        sa.Column("done_chunks", sa.Integer(), nullable=False),
        sa.Column("eval_report", postgresql.JSONB(), nullable=True),
        sa.Column("eval_passed", sa.Boolean(), nullable=True),
        sa.Column("force_reason", sa.String(512), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("switched_by", sa.String(64), nullable=True),
        sa.Column("switched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retire_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_detail", sa.String(1024), nullable=True),
        sa.Column("lease_token", UUID, nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_space_migration")),
        sa.ForeignKeyConstraint(
            ["kb_id"],
            ["knowledge_base.id"],
            name=op.f("fk_kb_space_migration_kb_id_knowledge_base"),
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "uq_kb_space_migration_kb_open",
        "kb_space_migration",
        ["kb_id"],
        unique=True,
        postgresql_where=sa.text("status NOT IN ('retired', 'canceled')"),
    )
    op.create_index(
        "ix_kb_space_migration_kb_created",
        "kb_space_migration",
        ["kb_id", sa.text("created_at DESC")],
    )
    op.create_table(
        "kb_term",
        sa.Column("id", UUID, nullable=False),
        sa.Column("kb_id", UUID, nullable=False),
        sa.Column("term", sa.String(64), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_term")),
        sa.ForeignKeyConstraint(
            ["kb_id"],
            ["knowledge_base.id"],
            name=op.f("fk_kb_term_kb_id_knowledge_base"),
            ondelete="CASCADE",
        ),
    )
    op.create_index("uq_kb_term_kb_term", "kb_term", ["kb_id", "term"], unique=True)
    op.create_table(
        "kb_eval_case",
        sa.Column("id", UUID, nullable=False),
        sa.Column("kb_id", UUID, nullable=False),
        sa.Column("question", sa.String(500), nullable=False),
        sa.Column("expected_paragraph_ids", postgresql.ARRAY(UUID), nullable=False),
        sa.Column("expected_paragraph_shas", postgresql.ARRAY(sa.String(64)), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_eval_case")),
        sa.CheckConstraint(
            "cardinality(expected_paragraph_shas) = cardinality(expected_paragraph_ids)",
            name=op.f("ck_kb_eval_case_expected_aligned"),
        ),
        sa.ForeignKeyConstraint(
            ["kb_id"],
            ["knowledge_base.id"],
            name=op.f("fk_kb_eval_case_kb_id_knowledge_base"),
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_kb_eval_case_kb_id", "kb_eval_case", ["kb_id"])


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gin")
    _create_knowledge_base()
    _create_document()
    _create_paragraph_and_chunk()
    _create_chunk_vector()
    _create_migration_term_eval()


def downgrade() -> None:
    for table in (
        "kb_eval_case",
        "kb_term",
        "kb_space_migration",
        "kb_chunk_vector",
        "kb_chunk",
        "kb_paragraph",
        "kb_document",
        "knowledge_base",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
