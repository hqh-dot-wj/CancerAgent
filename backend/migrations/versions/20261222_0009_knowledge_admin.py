"""知识库管理补强：库级统计、查询改写模型、文档阶段时间、段落来源与手工删除记录。

Revision ID: 20261222_0009
Revises: 20261222_0008
Create Date: 2026-12-22 12:00:00

- 设计见 docs/design/knowledge-admin-v2.md 第 2 节；
- 非空新列先带临时 server_default 回填老数据，随后去掉服务端默认值，与 ORM 元数据一致；
- 查询改写模型原先存在 retrieval_defaults 的 query_model_or_route 键里，搬到新列并删掉这个键；
  降级时搬回去，同时删掉新版才认的 rewrite_query 键；
- 库级统计按 app/knowledge/counts.py 的口径对所有 active 的库算一次（语句是那边的副本）；
- 迁移前已经在线改过的段落认不出来，一律记为 parsed。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261222_0009"
down_revision = "20261222_0008"
branch_labels = None
depends_on = None

KB_TABLE = "knowledge_base"
DOCUMENT_TABLE = "kb_document"
PARAGRAPH_TABLE = "kb_paragraph"
MIGRATION_TABLE = "kb_space_migration"
ZERO = sa.text("0")
EMPTY_JSON = sa.text("'{}'::jsonb")
EMPTY_TEXT_ARRAY = sa.text("'{}'::varchar[]")
QUERY_MODEL_KEY = "query_model_or_route"

# 改写模型从 retrieval_defaults 的键搬到新列：只搬非空字符串，JSON null、空串都按「没配」处理
_MOVE_QUERY_MODEL_UP_SQL = """
UPDATE knowledge_base
SET query_model_or_route = NULLIF(
      left(btrim(retrieval_defaults ->> 'query_model_or_route'), 128), ''
    ),
    retrieval_defaults = retrieval_defaults - 'query_model_or_route'
WHERE (retrieval_defaults -> 'query_model_or_route') IS NOT NULL
"""

_MOVE_QUERY_MODEL_DOWN_SQL = """
UPDATE knowledge_base
SET retrieval_defaults = retrieval_defaults
      || jsonb_build_object('query_model_or_route', query_model_or_route)
WHERE query_model_or_route IS NOT NULL
"""

# 降级前的代码不认 rewrite_query 键
_DROP_REWRITE_KEY_SQL = """
UPDATE knowledge_base
SET retrieval_defaults = retrieval_defaults - 'rewrite_query'
WHERE (retrieval_defaults -> 'rewrite_query') IS NOT NULL
"""

KB_COUNT_COLUMNS: tuple[tuple[str, type[sa.types.TypeEngine[int]]], ...] = (
    ("paragraph_count", sa.Integer),
    ("question_count", sa.Integer),
    ("storage_bytes", sa.BigInteger),
    ("processing_count", sa.Integer),
    ("failed_count", sa.Integer),
)

# app/knowledge/counts.py 的 _REFRESH_COUNTS_SQL 副本：迁移不导入应用代码
_REFRESH_ALL_COUNTS_SQL = """
UPDATE knowledge_base AS kb
SET chunk_count = (
      SELECT count(*) FROM kb_chunk AS c
      WHERE c.kb_id = kb.id AND c.enabled AND c.source_type = 0
    ),
    question_count = (
      SELECT count(*) FROM kb_chunk AS c
      WHERE c.kb_id = kb.id AND c.enabled AND c.source_type = 1
    ),
    paragraph_count = (
      SELECT count(*) FROM kb_paragraph AS p
      JOIN kb_document AS d ON d.id = p.document_id AND p.doc_version = d.active_version
      WHERE p.kb_id = kb.id AND p.enabled AND d.enabled AND d.status <> 'deleting'
    ),
    document_count = (
      SELECT count(*) FROM kb_document AS d WHERE d.kb_id = kb.id AND d.status <> 'deleting'
    ),
    storage_bytes = (
      SELECT coalesce(sum(d.size_bytes), 0) FROM kb_document AS d
      WHERE d.kb_id = kb.id AND d.status <> 'deleting'
    ),
    processing_count = (
      SELECT count(*) FROM kb_document AS d
      WHERE d.kb_id = kb.id AND d.status IN ('uploading', 'processing')
    ),
    failed_count = (
      SELECT count(*) FROM kb_document AS d WHERE d.kb_id = kb.id AND d.status = 'failed'
    ),
    content_updated_at = (
      SELECT max(d.updated_at) FROM kb_document AS d
      WHERE d.kb_id = kb.id AND d.status <> 'deleting'
    )
WHERE kb.status = 'active'
"""

# 降级前的 chunk_count 口径：启用的分块都算（含关联问题）
_RESTORE_CHUNK_COUNT_SQL = """
UPDATE knowledge_base AS kb
SET chunk_count = (SELECT count(*) FROM kb_chunk AS c WHERE c.kb_id = kb.id AND c.enabled)
WHERE kb.status = 'active'
"""


def upgrade() -> None:
    _upgrade_knowledge_base()
    _upgrade_document()
    _upgrade_paragraph()
    op.add_column(
        MIGRATION_TABLE,
        sa.Column("backfill_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(_REFRESH_ALL_COUNTS_SQL)


def downgrade() -> None:
    op.drop_column(MIGRATION_TABLE, "backfill_started_at")
    op.drop_constraint(op.f("ck_kb_paragraph_origin"), PARAGRAPH_TABLE, type_="check")
    op.drop_column(PARAGRAPH_TABLE, "origin_sha")
    op.drop_column(PARAGRAPH_TABLE, "origin")
    for name in ("removed_paragraph_shas", "ready_at", "build_started_at", "stage_timings"):
        op.drop_column(DOCUMENT_TABLE, name)
    op.execute(_MOVE_QUERY_MODEL_DOWN_SQL)
    op.execute(_DROP_REWRITE_KEY_SQL)
    op.drop_column(KB_TABLE, QUERY_MODEL_KEY)
    op.drop_column(KB_TABLE, "content_updated_at")
    for name, _type in reversed(KB_COUNT_COLUMNS):
        op.drop_column(KB_TABLE, name)
    op.execute(_RESTORE_CHUNK_COUNT_SQL)


def _upgrade_knowledge_base() -> None:
    for name, column_type in KB_COUNT_COLUMNS:
        op.add_column(KB_TABLE, sa.Column(name, column_type(), nullable=False, server_default=ZERO))
        op.alter_column(KB_TABLE, name, server_default=None)
    op.add_column(
        KB_TABLE, sa.Column("content_updated_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(KB_TABLE, sa.Column(QUERY_MODEL_KEY, sa.String(128), nullable=True))
    op.execute(_MOVE_QUERY_MODEL_UP_SQL)


def _upgrade_document() -> None:
    op.add_column(
        DOCUMENT_TABLE,
        sa.Column("stage_timings", postgresql.JSONB(), nullable=False, server_default=EMPTY_JSON),
    )
    op.add_column(
        DOCUMENT_TABLE, sa.Column("build_started_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(DOCUMENT_TABLE, sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        DOCUMENT_TABLE,
        sa.Column(
            "removed_paragraph_shas",
            postgresql.ARRAY(sa.String(64)),
            nullable=False,
            server_default=EMPTY_TEXT_ARRAY,
        ),
    )
    op.alter_column(DOCUMENT_TABLE, "stage_timings", server_default=None)
    op.alter_column(DOCUMENT_TABLE, "removed_paragraph_shas", server_default=None)


def _upgrade_paragraph() -> None:
    op.add_column(
        PARAGRAPH_TABLE,
        sa.Column("origin", sa.String(8), nullable=False, server_default="parsed"),
    )
    op.add_column(PARAGRAPH_TABLE, sa.Column("origin_sha", sa.String(64), nullable=True))
    op.alter_column(PARAGRAPH_TABLE, "origin", server_default=None)
    op.create_check_constraint(
        op.f("ck_kb_paragraph_origin"),
        PARAGRAPH_TABLE,
        "origin IN ('parsed', 'edited', 'added')",
    )
