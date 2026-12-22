"""知识库的表（docs/design/knowledge-v1.md 第 2 节）。

文本层（段落、分块、tsv）和模型无关；向量层 kb_chunk_vector 按向量空间分区，
分区和它的 HNSW 索引由 app.knowledge.vectors.layout 在用到某个空间时创建。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin, VersionedMixin
from app.knowledge.enums import (
    DocumentSourceType,
    DocumentStatus,
    EvalRunStatus,
    FigureMode,
    KnowledgeBaseStatus,
    MissedQuerySource,
    MissedQueryStatus,
    ParagraphOrigin,
    ParseMode,
)

# 每份文档最多处理的图片数：默认值与上下限（knowledge-figures-v1.md 第 7 节）
FIGURE_MAX_DEFAULT = 50
FIGURE_MAX_LOWER = 1
FIGURE_MAX_UPPER = 500


def _in(column: str, values: type[StrEnum]) -> str:
    """枚举取值写成 CHECK 约束，库里不会出现代码不认识的状态。"""
    quoted = ", ".join(f"'{member.value}'" for member in values)
    return f"{column} IN ({quoted})"


class KnowledgeBaseTable(Base, UUIDPrimaryKeyMixin, TimestampMixin, VersionedMixin):
    __tablename__ = "knowledge_base"
    __table_args__ = (
        CheckConstraint(_in("status", KnowledgeBaseStatus), name="status"),
        CheckConstraint(_in("parse_mode", ParseMode), name="parse_mode"),
        CheckConstraint(_in("figure_mode", FigureMode), name="figure_mode"),
        CheckConstraint(
            f"figure_max_per_document BETWEEN {FIGURE_MAX_LOWER} AND {FIGURE_MAX_UPPER}",
            name="figure_max",
        ),
        # 图片要发给外部模型：开图片理解必须先允许外发解析
        CheckConstraint(
            f"figure_mode = '{FigureMode.OFF.value}' OR allow_external_parse",
            name="figure_external",
        ),
        CheckConstraint(
            "pending_space_id IS NULL OR pending_space_id <> space_id", name="pending_space"
        ),
        CheckConstraint(
            "previous_space_id IS NULL OR previous_space_id <> space_id", name="previous_space"
        ),
        CheckConstraint(
            "pending_space_id IS NULL OR previous_space_id IS NULL "
            "OR pending_space_id <> previous_space_id",
            name="pending_previous",
        ),
        Index("ix_knowledge_base_owner_id", "owner_id"),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=KnowledgeBaseStatus.ACTIVE.value
    )
    space_id: Mapped[int] = mapped_column(Integer, nullable=False)
    pending_space_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    previous_space_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    parse_mode: Mapped[str] = mapped_column(String(8), nullable=False, default=ParseMode.AUTO.value)
    allow_external_parse: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ocr_model_or_route: Mapped[str | None] = mapped_column(String(128), nullable=True)
    rerank_model_or_route: Mapped[str | None] = mapped_column(String(128), nullable=True)
    figure_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default=FigureMode.OFF.value
    )
    figure_model_or_route: Mapped[str | None] = mapped_column(String(128), nullable=True)
    figure_max_per_document: Mapped[int] = mapped_column(
        Integer, nullable=False, default=FIGURE_MAX_DEFAULT
    )
    chunk_policy: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    retrieval_defaults: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    access_controlled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    term_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    document_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_eval: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # 以下统计由 counts.py 的同一条 UPDATE 维护（knowledge-admin-v2.md 第 2.1 节）
    paragraph_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    question_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    storage_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    processing_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    query_model_or_route: Mapped[str | None] = mapped_column(String(128), nullable=True)


class DocumentTable(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "kb_document"
    __table_args__ = (
        CheckConstraint(_in("status", DocumentStatus), name="status"),
        CheckConstraint(_in("source_type", DocumentSourceType), name="source_type"),
        # figure 阶段（图片转文字）在迁移 0006 里先放开，F3 起由流水线使用
        CheckConstraint(
            "stage IS NULL OR stage IN ('parse', 'ocr', 'figure', 'chunk', 'embed')", name="stage"
        ),
        Index(
            "uq_kb_document_kb_sha256_alive",
            "kb_id",
            "sha256",
            unique=True,
            postgresql_where=text("status <> 'deleting'"),
        ),
        Index("ix_kb_document_kb_created", "kb_id", text("created_at DESC")),
        Index("ix_kb_document_tags", "tags", postgresql_using="gin"),
        Index(
            "ix_kb_document_reconcile",
            "status",
            "lease_until",
            postgresql_where=text("status IN ('uploading', 'processing', 'deleting')"),
        ),
    )

    kb_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_base.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    stage: Mapped[str | None] = mapped_column(String(16), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    active_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    build_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    parse_report: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    ocr_jobs: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    uploaded_by: Mapped[str] = mapped_column(String(64), nullable=False)
    source_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default=DocumentSourceType.FILE.value
    )
    source_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(64)), nullable=False, default=list)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 本次构建的各阶段时间（knowledge-admin-v2.md 第 2.2 节），与内容报告 parse_report 分开写
    stage_timings: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    build_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 手工删除的源文件段落的哈希：重建时源文件这段没变就保持删除（第 4 节）
    removed_paragraph_shas: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), nullable=False, default=list
    )


class ParagraphTable(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "kb_paragraph"
    __table_args__ = (
        CheckConstraint(_in("origin", ParagraphOrigin), name="origin"),
        Index("ix_kb_paragraph_doc_version", "document_id", "doc_version", "position"),
        # 评测按内容找段落：重建后段落 id 会变，内容哈希不变
        Index("ix_kb_paragraph_kb_sha", "kb_id", "content_sha"),
    )

    kb_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("kb_document.id", ondelete="CASCADE"),
        nullable=False,
    )
    doc_version: Mapped[int] = mapped_column(Integer, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    title_path: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha: Mapped[str] = mapped_column(String(64), nullable=False)  # text.paragraph_sha
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    origin: Mapped[str] = mapped_column(
        String(8), nullable=False, default=ParagraphOrigin.PARSED.value
    )
    # origin = edited 时为第一次手改之前的 content_sha（源文件里的哈希）；其余为空
    origin_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)


class ChunkTable(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "kb_chunk"
    __table_args__ = (
        # 需要 btree_gin：uuid 与 tsvector 放进同一个 GIN 索引，按库过滤和全文匹配一次完成
        Index(
            "ix_kb_chunk_kb_tsv",
            "kb_id",
            "tsv",
            postgresql_using="gin",
            postgresql_where=text("enabled"),
        ),
        Index("ix_kb_chunk_doc_version", "document_id", "doc_version"),
        Index("ix_kb_chunk_kb_id_id", "kb_id", "id"),
        Index("ix_kb_chunk_paragraph_id", "paragraph_id"),
    )

    kb_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("kb_document.id", ondelete="CASCADE"),
        nullable=False,
    )
    paragraph_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("kb_paragraph.id", ondelete="CASCADE"),
        nullable=False,
    )
    doc_version: Mapped[int] = mapped_column(Integer, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    source_type: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    tsv: Mapped[str] = mapped_column(TSVECTOR, nullable=False)
    analyzer_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    term_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ChunkVectorTable(Base):
    """按 space_id 做 LIST 分区的父表。不写维度：维度由各分区索引的表达式决定。"""

    __tablename__ = "kb_chunk_vector"
    __table_args__ = ({"postgresql_partition_by": "LIST (space_id)"},)

    # chunk_id 在前：级联删除和按分块写入都走主键
    chunk_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("kb_chunk.id", ondelete="CASCADE"),
        primary_key=True,
    )
    space_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kb_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    content_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding: Mapped[Any] = mapped_column(Vector(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SpaceMigrationTable(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "kb_space_migration"
    __table_args__ = (
        Index(
            "uq_kb_space_migration_kb_open",
            "kb_id",
            unique=True,
            postgresql_where=text("status NOT IN ('retired', 'canceled')"),
        ),
        Index("ix_kb_space_migration_kb_created", "kb_id", text("created_at DESC")),
    )

    kb_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_base.id", ondelete="CASCADE"),
        nullable=False,
    )
    from_space_id: Mapped[int] = mapped_column(Integer, nullable=False)
    to_space_id: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    auto_switch: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cursor_chunk_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    sweep_round: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    done_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    eval_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    eval_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    force_reason: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    switched_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    switched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retire_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 进入回填的时间：算回填速率与预计剩余（knowledge-admin-v2.md 第 2.4 节）
    backfill_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TermTable(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "kb_term"
    __table_args__ = (Index("uq_kb_term_kb_term", "kb_id", "term", unique=True),)

    kb_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_base.id", ondelete="CASCADE"),
        nullable=False,
    )
    term: Mapped[str] = mapped_column(String(64), nullable=False)
    synonyms: Mapped[list[str]] = mapped_column(ARRAY(String(64)), nullable=False, default=list)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class EvalCaseTable(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "kb_eval_case"
    __table_args__ = (
        CheckConstraint(
            "cardinality(expected_paragraph_shas) = cardinality(expected_paragraph_ids)",
            name="expected_aligned",
        ),
        Index("ix_kb_eval_case_kb_id", "kb_id"),
    )

    kb_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_base.id", ondelete="CASCADE"),
        nullable=False,
    )
    question: Mapped[str] = mapped_column(String(500), nullable=False)
    expected_paragraph_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False
    )
    # 和 ids 一一对应：建用例时按段落内容算好；评测按它匹配，重建后用例仍然有效
    expected_paragraph_shas: Mapped[list[str]] = mapped_column(ARRAY(String(64)), nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)


class EvalRunTable(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """评测作业（第 2.9 节）：接口提交，worker 凭租约执行。

    部分唯一索引保证一个库同时只有一个未结束的作业（取值同 ACTIVE_EVAL_RUN_STATUSES，单测核对）。
    """

    __tablename__ = "kb_eval_run"
    __table_args__ = (
        CheckConstraint(_in("status", EvalRunStatus), name="status"),
        Index(
            "uq_kb_eval_run_kb_active",
            "kb_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
        Index("ix_kb_eval_run_kb_created", "kb_id", text("created_at DESC")),
    )

    kb_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_base.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    options: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    requested_by: Mapped[str] = mapped_column(String(64), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 成功时的报告，和写进知识库 last_eval 的内容相同
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MissedQueryTable(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """零命中与待优化问题回流池（knowledge-v2.md 第 1.4 节）。"""

    __tablename__ = "kb_missed_query"
    __table_args__ = (
        CheckConstraint(_in("source", MissedQuerySource), name="source"),
        CheckConstraint(_in("status", MissedQueryStatus), name="status"),
        Index(
            "uq_kb_missed_query_open",
            "kb_id",
            "query_norm",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        Index("ix_kb_missed_query_kb_status_seen", "kb_id", "status", text("last_seen_at DESC")),
    )

    kb_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_base.id", ondelete="CASCADE"),
        nullable=False,
    )
    query_norm: Mapped[str] = mapped_column(String(500), nullable=False)
    query_text: Mapped[str] = mapped_column(String(500), nullable=False)
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default=MissedQuerySource.RUNTIME.value
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=MissedQueryStatus.OPEN.value
    )
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    top_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
