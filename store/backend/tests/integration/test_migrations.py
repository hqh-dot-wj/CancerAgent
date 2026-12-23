"""迁移：空库升级到最新，和 ORM 元数据没有差别；审计表只能追加；能退回空库再升级。

migrations/env.py 自己用 asyncio.run，所以这里的测试是同步函数，并让 asyncio.run 用 Selector 循环。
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
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from app.tables import StoreBase

pytestmark = pytest.mark.integration
MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
AUDIT_ROW = (
    "INSERT INTO store_audit_event (at, action, target_type, outcome, summary) "
    "VALUES (now(), 'account.login', 'account', 'success', '{}')"
)


def _selector_run(original: Callable[..., Any]) -> Callable[..., Any]:
    def run(main: Coroutine[Any, Any, Any], **kwargs: Any) -> Any:
        return original(main, **({"loop_factory": asyncio.SelectorEventLoop} | kwargs))

    return run


@pytest.fixture
def engine(pg_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """同一个容器里另建的空库，env.py 经 STORE_DATABASE_URL 用上它。"""
    name = f"store_migration_{uuid.uuid4().hex[:12]}"
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(pg_url).set(database=name)
    monkeypatch.setenv("STORE_DATABASE_URL", url.render_as_string(hide_password=False))
    monkeypatch.setattr(asyncio, "run", _selector_run(asyncio.run))
    target = create_engine(url, poolclass=NullPool)
    try:
        yield target
    finally:
        target.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def config() -> Config:
    """不读 alembic.ini，免得 fileConfig 改掉 pytest 的日志设置。"""
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


def _tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names()) - {"alembic_version"}


def _names(engine: Engine, table: str) -> set[str]:
    """库里的约束名和索引名；PostgreSQL 给唯一约束建的同名索引不重复算。"""
    inspector = inspect(engine)
    found = [
        *inspector.get_check_constraints(table),
        *inspector.get_unique_constraints(table),
        *inspector.get_foreign_keys(table),
        *inspector.get_indexes(table),
    ]
    return {str(item["name"]) for item in found}


def _model_names(table: str) -> set[str]:
    model = StoreBase.metadata.tables[table]
    constraints = {str(item.name) for item in model.constraints if item is not model.primary_key}
    return constraints | {str(index.name) for index in model.indexes}


def test_upgrade_matches_models_and_downgrades(engine: Engine, config: Config) -> None:
    command.upgrade(config, "head")
    with engine.connect() as conn:
        context = MigrationContext.configure(
            conn, opts={"compare_type": True, "compare_server_default": True}
        )
        assert compare_metadata(context, StoreBase.metadata) == []
    assert _tables(engine) == set(StoreBase.metadata.tables)
    for table in StoreBase.metadata.tables:
        assert _names(engine, table) == _model_names(table), table

    command.downgrade(config, "base")
    assert _tables(engine) == set()
    command.upgrade(config, "head")
    assert _tables(engine) == set(StoreBase.metadata.tables)


@pytest.mark.security
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE store_audit_event SET action = 'x'",
        "DELETE FROM store_audit_event",
        "TRUNCATE store_audit_event",
    ],
)
def test_audit_is_append_only(engine: Engine, config: Config, statement: str) -> None:
    command.upgrade(config, "head")
    with engine.begin() as conn:
        conn.execute(text(AUDIT_ROW))
    with pytest.raises(DBAPIError, match="只允许追加"), engine.begin() as conn:
        conn.execute(text(statement))
