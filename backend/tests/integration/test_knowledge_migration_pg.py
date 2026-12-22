"""迁移测试：知识库表的升级、降级与 ORM 元数据一致（0003 建表、0005 评测作业、0006 图片设置）。

- upgrade head 后，知识库表和 ORM 元数据无差异（compare_metadata），约束、索引名一致；
- 向量父表是按 space_id 的 LIST 分区表，应用建的分区不影响迁移；
- downgrade 到上一版本删掉全部知识库表（连同分区），再升级仍然成功；
- 评测作业表单独降级、再升级：只增删 kb_eval_run，其余知识库表不动；
- 图片设置单独降级、再升级：老库补成 off、50，停在 figure 阶段的文档降级后改记成 chunk；
- 0009 单独降级、再升级：改写模型在 JSON 键和新列之间来回搬，库级统计按新口径重算。

写法同 test_iam_migration_pg.py：同一容器里另建空库，Selector 事件循环驱动 env.py 的 asyncio.run。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import CheckConstraint, Engine, Table, create_engine, inspect, make_url, text
from sqlalchemy.pool import NullPool

from app.core.database import Base

pytestmark = pytest.mark.integration

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
PREVIOUS_REVISION = "20261220_0002"
BEFORE_EVAL_RUNS_REVISION = "20261221_0004"
BEFORE_FIGURES_REVISION = "20261221_0005"
BEFORE_V2_REVISION = "20261221_0006"
BEFORE_ADMIN_REVISION = "20261222_0008"
ADMIN_KB_COLUMNS = {
    "paragraph_count",
    "question_count",
    "storage_bytes",
    "processing_count",
    "failed_count",
    "content_updated_at",
    "query_model_or_route",
}
ADMIN_DOCUMENT_COLUMNS = {"stage_timings", "build_started_at", "ready_at", "removed_paragraph_shas"}
FIGURE_COLUMNS = {"figure_mode", "figure_model_or_route", "figure_max_per_document"}
V2_DOCUMENT_COLUMNS = {"source_type", "source_url", "tags", "expires_at"}
EVAL_RUN_TABLE = "kb_eval_run"
MISSED_QUERY_TABLE = "kb_missed_query"
KNOWLEDGE_TABLES = frozenset(
    {
        "knowledge_base",
        "kb_document",
        "kb_paragraph",
        "kb_chunk",
        "kb_chunk_vector",
        "kb_space_migration",
        "kb_term",
        "kb_eval_case",
        EVAL_RUN_TABLE,
        MISSED_QUERY_TABLE,
    }
)


def _selector_run[T](original: Callable[..., T]) -> Callable[..., T]:
    def run(main: Coroutine[Any, Any, Any], *, debug: bool | None = None, **kwargs: Any) -> T:
        kwargs.setdefault("loop_factory", asyncio.SelectorEventLoop)
        return original(main, debug=debug, **kwargs)

    return run


@pytest.fixture
def migration_url(pg_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    name = f"kb_migration_{uuid.uuid4().hex[:12]}"
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(pg_url).set(database=name).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(asyncio, "run", _selector_run(asyncio.run))
    try:
        yield url
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


@pytest.fixture
def engine(migration_url: str) -> Iterator[Engine]:
    sync_engine = create_engine(migration_url, poolclass=NullPool)
    try:
        yield sync_engine
    finally:
        sync_engine.dispose()


def _only_knowledge(name: str | None, type_: str, *_args: Any) -> bool:
    return type_ != "table" or name in KNOWLEDGE_TABLES


def _schema_diff(engine: Engine) -> list[Any]:
    with engine.connect() as conn:
        context = MigrationContext.configure(
            conn,
            opts={
                "compare_type": True,
                "compare_server_default": True,
                "include_name": _only_knowledge,
                "include_object": lambda obj, name, type_, *rest: _only_knowledge(name, type_),
            },
        )
        return list(compare_metadata(context, Base.metadata))


def _model_names(table: Table) -> dict[str, set[str]]:
    return {
        "pk": {str(table.primary_key.name)},
        "fk": {str(fk.name) for fk in table.foreign_key_constraints},
        "ck": {str(c.name) for c in table.constraints if isinstance(c, CheckConstraint)},
        "ix": {str(index.name) for index in table.indexes},
    }


def _database_names(engine: Engine, table: str) -> dict[str, set[str]]:
    inspector = inspect(engine)
    return {
        "pk": {str(inspector.get_pk_constraint(table)["name"])},
        "fk": {str(fk["name"]) for fk in inspector.get_foreign_keys(table)},
        "ck": {str(ck["name"]) for ck in inspector.get_check_constraints(table)},
        "ix": {str(ix["name"]) for ix in inspector.get_indexes(table)},
    }


def _knowledge_tables_in(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names()) & KNOWLEDGE_TABLES


def test_upgrade_head_matches_models(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    assert _knowledge_tables_in(engine) == KNOWLEDGE_TABLES
    assert _schema_diff(engine) == []
    for name in sorted(KNOWLEDGE_TABLES):
        assert _database_names(engine, name) == _model_names(Base.metadata.tables[name]), name
    with engine.connect() as conn:
        strategy = conn.execute(
            text(
                "SELECT partstrat FROM pg_partitioned_table "
                "WHERE partrelid = 'kb_chunk_vector'::regclass"
            )
        ).scalar_one()
        extensions = set(conn.execute(text("SELECT extname FROM pg_extension")).scalars())
    assert strategy == "l"
    assert {"vector", "btree_gin"} <= extensions


def test_downgrade_drops_tables_and_partitions(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    with engine.begin() as conn:
        conn.execute(
            text("CREATE TABLE kb_chunk_vector_s9 PARTITION OF kb_chunk_vector FOR VALUES IN (9)")
        )
    command.downgrade(alembic_config, PREVIOUS_REVISION)
    assert _knowledge_tables_in(engine) == set()
    assert "kb_chunk_vector_s9" not in inspect(engine).get_table_names()
    command.upgrade(alembic_config, "head")
    assert _knowledge_tables_in(engine) == KNOWLEDGE_TABLES


def test_eval_runs_downgrade_and_upgrade(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    command.downgrade(alembic_config, BEFORE_EVAL_RUNS_REVISION)
    assert _knowledge_tables_in(engine) == KNOWLEDGE_TABLES - {EVAL_RUN_TABLE, MISSED_QUERY_TABLE}
    command.upgrade(alembic_config, "head")
    assert _knowledge_tables_in(engine) == KNOWLEDGE_TABLES
    expected = _model_names(Base.metadata.tables[EVAL_RUN_TABLE])
    assert _database_names(engine, EVAL_RUN_TABLE) == expected


def _kb_columns(engine: Engine) -> set[str]:
    return {str(column["name"]) for column in inspect(engine).get_columns("knowledge_base")}


def test_figure_settings_downgrade_and_upgrade(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, BEFORE_FIGURES_REVISION)
    kb_id, doc_id = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO knowledge_base (id, name, owner_id, status, space_id, parse_mode, "
                "allow_external_parse, chunk_policy, retrieval_defaults, access_controlled, "
                "term_version, chunk_count, document_count) VALUES (:id, '老库', 'u_1', 'active', "
                "1, 'auto', false, '{}', '{}', false, 0, 0, 0)"
            ),
            {"id": kb_id},
        )
    command.upgrade(alembic_config, BEFORE_V2_REVISION)
    with engine.begin() as conn:
        row = conn.execute(
            text(
                "SELECT figure_mode, figure_model_or_route, figure_max_per_document "
                "FROM knowledge_base WHERE id = :id"
            ),
            {"id": kb_id},
        ).one()
        assert tuple(row) == ("off", None, 50)
        conn.execute(
            text(
                "INSERT INTO kb_document (id, kb_id, name, mime_type, size_bytes, sha256, "
                "storage_key, status, stage, enabled, active_version, parse_report, attempts, "
                "uploaded_by) VALUES (:id, :kb, 'a.pdf', 'application/pdf', 1, repeat('0', 64), "
                "'k', 'processing', 'figure', true, 0, '{}', 0, 'u_1')"
            ),
            {"id": doc_id, "kb": kb_id},
        )
    command.downgrade(alembic_config, BEFORE_FIGURES_REVISION)
    assert _kb_columns(engine).isdisjoint(FIGURE_COLUMNS)
    with engine.connect() as conn:
        stage = conn.execute(
            text("SELECT stage FROM kb_document WHERE id = :id"), {"id": doc_id}
        ).scalar_one()
    assert stage == "chunk"
    command.upgrade(alembic_config, "head")
    assert _kb_columns(engine) >= FIGURE_COLUMNS
    expected = _model_names(Base.metadata.tables["knowledge_base"])
    assert _database_names(engine, "knowledge_base") == expected


def test_v2_downgrade_and_upgrade(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, BEFORE_V2_REVISION)
    kb_id, doc_id, para_id, term_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO knowledge_base (id, name, owner_id, status, space_id, parse_mode, "
                "allow_external_parse, figure_mode, figure_max_per_document, chunk_policy, "
                "retrieval_defaults, access_controlled, term_version, chunk_count, "
                "document_count) VALUES (:id, '老库', 'u_1', 'active', 1, 'auto', false, 'off', "
                "50, '{}', '{}', false, 0, 0, 1)"
            ),
            {"id": kb_id},
        )
        conn.execute(
            text(
                "INSERT INTO kb_document (id, kb_id, name, mime_type, size_bytes, sha256, "
                "storage_key, status, enabled, active_version, parse_report, attempts, "
                "uploaded_by) VALUES (:id, :kb, 'a.txt', 'text/plain', 5, repeat('1', 64), "
                "'k', 'ready', true, 1, '{}', 0, 'u_1')"
            ),
            {"id": doc_id, "kb": kb_id},
        )
        conn.execute(
            text(
                "INSERT INTO kb_paragraph (id, kb_id, document_id, doc_version, position, "
                "title_path, content, content_sha, token_count) "
                "VALUES (:id, :kb, :doc, 1, 0, '{}', '正文', repeat('2', 64), 2)"
            ),
            {"id": para_id, "kb": kb_id, "doc": doc_id},
        )
        term_sql = "INSERT INTO kb_term (id, kb_id, term, created_by) VALUES (:id, :kb, 't', 'u_1')"
        conn.execute(text(term_sql), {"id": term_id, "kb": kb_id})
    command.upgrade(alembic_config, "head")
    with engine.connect() as conn:
        doc_row = conn.execute(
            text("SELECT source_type, tags, expires_at FROM kb_document WHERE id = :id"),
            {"id": doc_id},
        ).one()
        para_enabled = conn.execute(
            text("SELECT enabled FROM kb_paragraph WHERE id = :id"), {"id": para_id}
        ).scalar_one()
        synonyms = conn.execute(
            text("SELECT synonyms FROM kb_term WHERE id = :id"), {"id": term_id}
        ).scalar_one()
    assert tuple(doc_row) == ("file", [], None)
    assert para_enabled is True
    assert synonyms == []
    command.downgrade(alembic_config, BEFORE_V2_REVISION)
    doc_cols = {str(c["name"]) for c in inspect(engine).get_columns("kb_document")}
    assert doc_cols.isdisjoint(V2_DOCUMENT_COLUMNS)
    assert MISSED_QUERY_TABLE not in inspect(engine).get_table_names()
    command.upgrade(alembic_config, "head")
    assert _schema_diff(engine) == []


def _seed_admin_fixture(engine: Engine) -> uuid.UUID:
    """0008 时的一个库：改写模型在 JSON 里，一份就绪文档，一个正文分块加一个关联问题分块。"""
    kb_id, doc_id, para_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO knowledge_base (id, name, owner_id, status, space_id, parse_mode, "
                "allow_external_parse, figure_mode, figure_max_per_document, chunk_policy, "
                "retrieval_defaults, access_controlled, term_version, chunk_count, "
                "document_count) VALUES (:id, '老库', 'u_1', 'active', 1, 'auto', false, 'off', "
                "50, '{}', CAST(:defaults AS jsonb), false, 0, 0, 0)"
            ),
            {"id": kb_id, "defaults": '{"top_n": 3, "query_model_or_route": "@rewrite"}'},
        )
        conn.execute(
            text(
                "INSERT INTO kb_document (id, kb_id, name, mime_type, size_bytes, sha256, "
                "storage_key, status, enabled, active_version, parse_report, attempts, "
                "uploaded_by, source_type, tags) VALUES (:id, :kb, 'a.txt', 'text/plain', 10, "
                "repeat('1', 64), 'k', 'ready', true, 1, '{}', 0, 'u_1', 'file', '{}')"
            ),
            {"id": doc_id, "kb": kb_id},
        )
        conn.execute(
            text(
                "INSERT INTO kb_paragraph (id, kb_id, document_id, doc_version, position, "
                "title_path, content, content_sha, token_count, enabled) "
                "VALUES (:id, :kb, :doc, 1, 0, '{}', '正文', repeat('2', 64), 2, true)"
            ),
            {"id": para_id, "kb": kb_id, "doc": doc_id},
        )
        for position, source_type in enumerate((0, 1)):
            conn.execute(
                text(
                    "INSERT INTO kb_chunk (id, kb_id, document_id, paragraph_id, doc_version, "
                    "position, source_type, content, content_sha, tsv, analyzer_version, "
                    "term_version, enabled) VALUES (:id, :kb, :doc, :para, 1, :pos, :st, '正文', "
                    "repeat('3', 64), ''::tsvector, 1, 0, true)"
                ),
                {
                    "id": uuid.uuid4(),
                    "kb": kb_id,
                    "doc": doc_id,
                    "para": para_id,
                    "pos": position,
                    "st": source_type,
                },
            )
    return kb_id


def test_admin_downgrade_and_upgrade(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, BEFORE_ADMIN_REVISION)
    kb_id = _seed_admin_fixture(engine)
    command.upgrade(alembic_config, "head")
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT query_model_or_route, retrieval_defaults, chunk_count, question_count, "
                "paragraph_count, document_count, storage_bytes, processing_count, failed_count, "
                "content_updated_at IS NOT NULL FROM knowledge_base WHERE id = :id"
            ),
            {"id": kb_id},
        ).one()
        para = conn.execute(
            text("SELECT origin, origin_sha FROM kb_paragraph WHERE kb_id = :id"), {"id": kb_id}
        ).one()
        doc = conn.execute(
            text(
                "SELECT stage_timings, removed_paragraph_shas, build_started_at, ready_at "
                "FROM kb_document WHERE kb_id = :id"
            ),
            {"id": kb_id},
        ).one()
    assert tuple(row) == ("@rewrite", {"top_n": 3}, 1, 1, 1, 1, 10, 0, 0, True)
    assert tuple(para) == ("parsed", None)
    assert tuple(doc) == ({}, [], None, None)
    assert _schema_diff(engine) == []
    expected = _model_names(Base.metadata.tables["kb_paragraph"])
    assert _database_names(engine, "kb_paragraph") == expected

    command.downgrade(alembic_config, BEFORE_ADMIN_REVISION)
    assert _kb_columns(engine).isdisjoint(ADMIN_KB_COLUMNS)
    doc_cols = {str(c["name"]) for c in inspect(engine).get_columns("kb_document")}
    assert doc_cols.isdisjoint(ADMIN_DOCUMENT_COLUMNS)
    with engine.connect() as conn:
        defaults, chunk_count = conn.execute(
            text("SELECT retrieval_defaults, chunk_count FROM knowledge_base WHERE id = :id"),
            {"id": kb_id},
        ).one()
    assert defaults == {"top_n": 3, "query_model_or_route": "@rewrite"}
    assert chunk_count == 2
    command.upgrade(alembic_config, "head")
    assert _schema_diff(engine) == []
