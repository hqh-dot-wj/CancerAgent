"""迁移测试：在集成测试的 PostgreSQL 容器里另建空库，程序化执行 alembic upgrade / downgrade。

- upgrade head 后，IAM 表与 audit_log 和 ORM 元数据无差异（compare_metadata），约束、索引名一致；
- audit_log 只追加：UPDATE / DELETE / TRUNCATE 都被触发器拒绝；
- 内置角色与 DEFAULT_ROLES 一致，超级管理员不能绑定到部门（CHECK 约束）；
- downgrade 能退回上一版本（含新结构写入的空操作人记录）并且可以再次升级，最终 downgrade base。

migrations/env.py 用 asyncio.run 驱动异步引擎；psycopg 异步模式在 Windows 上不支持默认的
Proactor 事件循环，所以测试期间让 asyncio.run 改用 Selector 循环。测试本身是同步函数，
断言用同步 psycopg 引擎，避免在已运行的事件循环里再调 asyncio.run。
"""

from __future__ import annotations

import asyncio
import uuid
from collections import defaultdict
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import (
    CheckConstraint,
    Engine,
    Table,
    UniqueConstraint,
    create_engine,
    inspect,
    make_url,
    text,
)
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.pool import NullPool

import app.core.audit  # noqa: F401  注册 audit_log 表
import app.iam.tables  # noqa: F401  注册 IAM 表
from app.core.database import Base
from app.iam.permissions import DEFAULT_ROLES, SUPER_ADMIN_ROLE_ID

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
PREVIOUS_REVISION = "20261219_0001"
IAM_TABLES = frozenset(
    {
        "app_user",
        "user_group",
        "user_group_closure",
        "user_group_member",
        "role",
        "role_permission",
        "role_binding",
        "resource_grant",
    }
)
CHECKED_TABLES = IAM_TABLES | {"audit_log"}
APPEND_ONLY_MESSAGE = "只允许追加"


def _selector_run[T](
    original: Callable[..., T],
) -> Callable[..., T]:
    def run(main: Coroutine[Any, Any, Any], *, debug: bool | None = None, **kwargs: Any) -> T:
        kwargs.setdefault("loop_factory", asyncio.SelectorEventLoop)
        return original(main, debug=debug, **kwargs)

    return run


@pytest.fixture
def migration_url(pg_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """同一容器里的一次性空库；返回它的异步连接串，并让 env.py 通过 DATABASE_URL 用上它。"""
    name = f"iam_migration_{uuid.uuid4().hex[:12]}"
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
    """不读 alembic.ini：env.py 只在有配置文件时调用 fileConfig，避免改掉 pytest 的日志配置。"""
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


def _only_checked_tables(name: str | None, type_: str, *_args: Any) -> bool:
    return type_ != "table" or name in CHECKED_TABLES


def _schema_diff(engine: Engine) -> list[Any]:
    with engine.connect() as conn:
        context = MigrationContext.configure(
            conn,
            opts={
                "compare_type": True,
                "compare_server_default": True,
                "include_name": _only_checked_tables,
                "include_object": lambda obj, name, type_, *rest: _only_checked_tables(name, type_),
            },
        )
        return list(compare_metadata(context, Base.metadata))


def _model_names(table: Table) -> dict[str, set[str]]:
    return {
        "pk": {str(table.primary_key.name)},
        "fk": {str(fk.name) for fk in table.foreign_key_constraints},
        "uq": {str(c.name) for c in table.constraints if isinstance(c, UniqueConstraint)},
        "ck": {str(c.name) for c in table.constraints if isinstance(c, CheckConstraint)},
        "ix": {str(index.name) for index in table.indexes},
    }


def _database_names(engine: Engine, table: str) -> dict[str, set[str]]:
    inspector = inspect(engine)
    indexes = inspector.get_indexes(table)
    return {
        "pk": {str(inspector.get_pk_constraint(table)["name"])},
        "fk": {str(fk["name"]) for fk in inspector.get_foreign_keys(table)},
        "uq": {str(uq["name"]) for uq in inspector.get_unique_constraints(table)},
        "ck": {str(ck["name"]) for ck in inspector.get_check_constraints(table)},
        "ix": {str(ix["name"]) for ix in indexes if not ix.get("duplicates_constraint")},
    }


def _assert_diff_detects_old_schema(engine: Engine) -> None:
    """对照组：退回旧版本后 compare_metadata 必须报出差异，证明「无差异」的断言不是空转。"""
    diff = _schema_diff(engine)
    flat = [entry for item in diff for entry in (item if isinstance(item, list) else [item])]
    added_tables = {entry[1].name for entry in flat if entry[0] == "add_table"}
    added_columns = {entry[3].name for entry in flat if entry[0] == "add_column"}
    added_indexes = {entry[1].name for entry in flat if entry[0] == "add_index"}
    nullable_changes = {entry[3] for entry in flat if entry[0] == "modify_nullable"}
    assert added_tables == IAM_TABLES
    assert {"actor_type", "category", "outcome", "trace_id"} <= added_columns
    assert {"ix_audit_log_at_id", "ix_audit_log_action_at"} <= added_indexes
    assert nullable_changes == {"actor_id", "resource_type", "resource_id"}


def _insert_audit_row(engine: Engine, action: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO audit_log (id, action, summary) "
                "VALUES (gen_random_uuid(), :action, '{}'::jsonb)"
            ),
            {"action": action},
        )


@pytest.mark.integration
def test_upgrade_head_matches_models(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    assert _schema_diff(engine) == []
    for name in sorted(CHECKED_TABLES):
        assert _database_names(engine, name) == _model_names(Base.metadata.tables[name]), name


@pytest.mark.integration
def test_audit_log_is_append_only(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    _insert_audit_row(engine, "auth.login")
    with engine.connect() as conn:
        row = conn.execute(text("SELECT actor_type, category, outcome FROM audit_log")).one()
    assert tuple(row) == ("user", "general", "success")
    for statement in (
        "UPDATE audit_log SET action = 'tampered'",
        "DELETE FROM audit_log",
        "TRUNCATE audit_log",
    ):
        with pytest.raises(DBAPIError, match=APPEND_ONLY_MESSAGE), engine.begin() as conn:
            conn.execute(text(statement))
    with engine.connect() as conn:
        assert conn.execute(text("SELECT action FROM audit_log")).scalars().all() == ["auth.login"]


@pytest.mark.integration
def test_seed_roles_and_super_admin_binding_check(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    with engine.connect() as conn:
        roles = conn.execute(text("SELECT id, name, description, is_system FROM role")).all()
        rows = conn.execute(text("SELECT role_id, permission FROM role_permission")).all()
    permissions: defaultdict[str, set[str]] = defaultdict(set)
    for role_id, code in rows:
        permissions[role_id].add(code)
    assert {tuple(role) for role in roles} == {
        (seed.id, seed.name, seed.description, seed.is_system) for seed in DEFAULT_ROLES
    }
    assert dict(permissions) == {s.id: set(s.permissions) for s in DEFAULT_ROLES if s.permissions}
    bind = text(
        "INSERT INTO role_binding (role_id, subject_type, subject_id) VALUES (:role, :type, :id)"
    )
    rejected = pytest.raises(IntegrityError, match="ck_role_binding_super_admin_user_only")
    with rejected, engine.begin() as conn:
        conn.execute(bind, {"role": SUPER_ADMIN_ROLE_ID, "type": "group", "id": "grp_x"})
    with engine.begin() as conn:
        conn.execute(bind, {"role": SUPER_ADMIN_ROLE_ID, "type": "user", "id": "usr_x"})
        conn.execute(bind, {"role": "role_builder", "type": "group", "id": "grp_x"})


@pytest.mark.integration
def test_downgrade_restores_previous_schema(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO audit_log (id, action, summary, actor_type) "
                "VALUES (gen_random_uuid(), 'auth.login', '{}'::jsonb, 'anonymous')"
            )
        )
    command.downgrade(alembic_config, PREVIOUS_REVISION)
    _assert_diff_detects_old_schema(engine)
    inspector = inspect(engine)
    assert IAM_TABLES.isdisjoint(inspector.get_table_names())
    columns = {column["name"]: column for column in inspector.get_columns("audit_log")}
    assert set(columns) == {
        "id",
        "actor_id",
        "action",
        "resource_type",
        "resource_id",
        "summary",
        "ip",
        "request_id",
        "at",
    }
    assert not any(
        columns[name]["nullable"] for name in ("actor_id", "resource_type", "resource_id")
    )
    assert {ix["name"] for ix in inspector.get_indexes("audit_log")} == {
        "ix_audit_log_resource_at",
        "ix_audit_log_actor_at",
    }
    with engine.begin() as conn:
        row = conn.execute(text("SELECT actor_id, resource_type, resource_id FROM audit_log"))
        assert tuple(row.one()) == ("anonymous", "", "")
        conn.execute(text("UPDATE audit_log SET action = action"))
    command.upgrade(alembic_config, "head")
    command.downgrade(alembic_config, "base")
    assert inspect(engine).get_table_names() == ["alembic_version"]
