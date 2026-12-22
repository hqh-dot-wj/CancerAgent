"""迁移测试：计量流水的升级、降级与 ORM 元数据一致（20261221_0004、20261222_0008）。

- upgrade head 后，model_usage_log 和 ORM 元数据无差异，幂等键是部分唯一索引；
- downgrade 到 0003 删掉幂等键的列与索引，已有的计量行保留，再升级仍然成功；
- 0008 加了归属四列与用量查询索引，provider_id、model_id 可空；降到 0007 删掉它们，
  模型为空的失败行随之删除，其余行保留。

写法同 test_knowledge_migration_pg.py：同一容器里另建空库，
Selector 事件循环驱动 env.py 的 asyncio.run。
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
from sqlalchemy import Engine, create_engine, inspect, make_url, text
from sqlalchemy.pool import NullPool

from app.core.database import Base

pytestmark = pytest.mark.integration

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
PREVIOUS_REVISION = "20261221_0003"
BEFORE_ATTRIBUTION = "20261221_0007"
TABLE = "model_usage_log"
INDEX = "uq_model_usage_log_idempotency_key"
ATTRIBUTION_COLUMNS = {"kb_id", "document_id", "purpose", "requested_target"}
USAGE_QUERY_INDEXES = {
    "ix_model_usage_created_brin",
    "ix_model_usage_kb_created",
    "ix_model_usage_provider_created",
    "ix_model_usage_cred_created",
    "ix_model_usage_user_created",
    "ix_model_usage_target_created",
}


def _selector_run[T](original: Callable[..., T]) -> Callable[..., T]:
    def run(main: Coroutine[Any, Any, Any], *, debug: bool | None = None, **kwargs: Any) -> T:
        kwargs.setdefault("loop_factory", asyncio.SelectorEventLoop)
        return original(main, debug=debug, **kwargs)

    return run


@pytest.fixture
def migration_url(pg_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    name = f"mh_usage_migration_{uuid.uuid4().hex[:12]}"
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


def _only_usage_log(name: str | None, type_: str, *_args: Any) -> bool:
    return type_ != "table" or name == TABLE


def _schema_diff(engine: Engine) -> list[Any]:
    with engine.connect() as conn:
        context = MigrationContext.configure(
            conn,
            opts={
                "compare_type": True,
                "include_name": _only_usage_log,
                "include_object": lambda obj, name, type_, *rest: _only_usage_log(name, type_),
            },
        )
        return list(compare_metadata(context, Base.metadata))


def _idempotency_index(engine: Engine) -> dict[str, Any] | None:
    found = [ix for ix in inspect(engine).get_indexes(TABLE) if ix["name"] == INDEX]
    return dict(found[0]) if found else None


def _columns(engine: Engine) -> set[str]:
    return {str(col["name"]) for col in inspect(engine).get_columns(TABLE)}


def _index_definition(engine: Engine) -> str:
    with engine.connect() as conn:
        return str(
            conn.execute(
                text("SELECT indexdef FROM pg_indexes WHERE indexname = :name"), {"name": INDEX}
            ).scalar_one()
        )


def test_upgrade_head_matches_models(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    assert _schema_diff(engine) == []
    orm_indexes = {str(ix.name) for ix in Base.metadata.tables[TABLE].indexes}
    db_indexes = {str(ix["name"]) for ix in inspect(engine).get_indexes(TABLE)}
    assert db_indexes == orm_indexes
    index = _idempotency_index(engine)
    assert index is not None
    assert index["unique"] is True
    assert index["column_names"] == ["idempotency_key"]
    assert "WHERE (idempotency_key IS NOT NULL)" in _index_definition(engine)


def test_downgrade_drops_key_and_keeps_rows(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO model_usage_log (id, provider_id, model_id, category, usage_metrics,"
                " idempotency_key) VALUES (:id, 'prv', 'mdl', 'ocr_doc', '{}', 'doc_parse_job:k')"
            ),
            {"id": uuid.uuid4()},
        )
    command.downgrade(alembic_config, PREVIOUS_REVISION)
    assert "idempotency_key" not in _columns(engine)
    assert _idempotency_index(engine) is None
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM model_usage_log")).scalar_one() == 1
    command.upgrade(alembic_config, "head")
    assert "idempotency_key" in _columns(engine)
    assert _idempotency_index(engine) is not None


def _nullable(engine: Engine, column: str) -> bool:
    found = [col for col in inspect(engine).get_columns(TABLE) if col["name"] == column]
    return bool(found[0]["nullable"])


def _insert_usage(engine: Engine, *, model_id: str | None, kb_id: str | None) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO model_usage_log (id, provider_id, model_id, category, usage_metrics,"
                " kb_id, purpose, requested_target)"
                " VALUES (:id, :provider_id, :model_id, 'embedding', '{}', :kb_id,"
                " 'ingest_embed', '@embed')"
            ),
            {
                "id": uuid.uuid4(),
                "provider_id": None if model_id is None else "prv",
                "model_id": model_id,
                "kb_id": kb_id,
            },
        )


def test_attribution_columns_and_indexes(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    assert _columns(engine) >= ATTRIBUTION_COLUMNS
    assert _nullable(engine, "provider_id")
    assert _nullable(engine, "model_id")
    db_indexes = {str(ix["name"]) for ix in inspect(engine).get_indexes(TABLE)}
    assert db_indexes >= USAGE_QUERY_INDEXES
    with engine.connect() as conn:
        brin = conn.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = :name"),
            {"name": "ix_model_usage_created_brin"},
        ).scalar_one()
    assert "USING brin" in str(brin)


def test_downgrade_attribution_keeps_attributed_rows(
    alembic_config: Config, engine: Engine
) -> None:
    command.upgrade(alembic_config, "head")
    _insert_usage(engine, model_id="mdl", kb_id="kb-1")
    # 选出候选之前就失败的行：没有供应商和模型，降级时删掉
    _insert_usage(engine, model_id=None, kb_id="kb-1")
    command.downgrade(alembic_config, BEFORE_ATTRIBUTION)
    assert not (ATTRIBUTION_COLUMNS & _columns(engine))
    assert not _nullable(engine, "model_id")
    db_indexes = {str(ix["name"]) for ix in inspect(engine).get_indexes(TABLE)}
    assert not (db_indexes & USAGE_QUERY_INDEXES)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM model_usage_log")).scalar_one() == 1
    command.upgrade(alembic_config, "head")
    assert _columns(engine) >= ATTRIBUTION_COLUMNS
