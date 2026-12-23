"""工具中心的集成测试（真实 PostgreSQL，docs/design/toolhub-v1.md）。按功能分节，后续批次往里加：

- 迁移 0011–0014：upgrade head 后十五张表（最后两张是技能的工作区和运行产出的文件）和 ORM
  元数据无差异，约束、索引名一致，CHECK 表达式、
  索引定义、列默认值和按元数据建的表逐条相同；枚举 CHECK 的取值和代码一致；外键的删除规则、
  next_sync_at 的部分索引；降级删掉这些表和工具的授权行，别的授权不动，再升级不报错；
  0013 单独降级只删从仓库装的工具，tool.install 只补给还带着 tool.manage 的内置管理员；
- 约束：唯一约束、操作随工具级联删除、绑定的操作随绑定级联删除、有绑定的工具删不掉（RESTRICT），
  成对出现的列、复核状态、取值范围、正则都由 CHECK 挡住；
- 默认授权：注册时授给全员「使用」，删除时删掉全部授权行；两个函数都不提交，跟着调用方的事务走；
  解析器在真实库上按 ID 取名称，停用、吊销的照样返回。

迁移的写法同 test_agent_runtime_tables_pg.py：同一容器里另建空库，Selector 事件循环驱动 env.py
的 asyncio.run。其余各节用 pg_session（按 ORM 元数据建表，第一节保证它和迁移一致）。
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import (
    CheckConstraint,
    Connection,
    Engine,
    Table,
    UniqueConstraint,
    create_engine,
    func,
    inspect,
    make_url,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from app.core.database import Base
from app.iam.permissions import EVERYONE, Level, ResourceType
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRef
from app.iam.tables import ResourceGrantTable
from app.runtime.tables import RunFileTable
from app.toolhub.enums import (
    AuthKind,
    CredentialMode,
    EgressScheme,
    HttpCredentialKind,
    PackageVersionStatus,
    ReviewStatus,
    RevokeReason,
    RiskLevel,
    SideEffectSource,
    StoreSyncError,
    StoreVersionStatus,
    SyncStatus,
    ToolSource,
    ToolStatus,
    ToolType,
)
from app.toolhub.function_tables import ToolFunctionDraftTable, ToolFunctionVersionTable
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.resources import ToolResolver, delete_tool_grants, grant_everyone_use
from app.toolhub.skill_tables import SkillWorkspaceTable
from app.toolhub.store_tables import (
    StorePackageTable,
    StorePackageVersionTable,
    StoreSyncStateTable,
    StoreTrustedMetadataTable,
)
from app.toolhub.tables import (
    EgressRuleTable,
    HttpCredentialTable,
    InstalledToolTable,
    ToolBindingOperationTable,
    ToolBindingTable,
    ToolOperationTable,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
PREVIOUS_REVISION = "20261222_0010"
FUNCTION_REVISION = "20261223_0012"
TABLES = frozenset(
    {
        "installed_tool",
        "tool_operation",
        "tool_binding",
        "tool_binding_operation",
        "http_credential",
        "egress_rule",
        ToolFunctionDraftTable.__tablename__,
        ToolFunctionVersionTable.__tablename__,
        StoreSyncStateTable.__tablename__,
        StoreTrustedMetadataTable.__tablename__,
        StorePackageTable.__tablename__,
        StorePackageVersionTable.__tablename__,
        ToolPackageVersionTable.__tablename__,
        SkillWorkspaceTable.__tablename__,
        RunFileTable.__tablename__,
    }
)
ENUM_CHECKS: dict[str, type[StrEnum]] = {
    "ck_installed_tool_type": ToolType,
    "ck_installed_tool_source": ToolSource,
    "ck_installed_tool_status": ToolStatus,
    "ck_installed_tool_auth_kind": AuthKind,
    "ck_installed_tool_credential_mode": CredentialMode,
    "ck_installed_tool_sync_status": SyncStatus,
    "ck_tool_operation_review_status": ReviewStatus,
    "ck_tool_operation_side_effect_source": SideEffectSource,
    "ck_http_credential_kind": HttpCredentialKind,
    "ck_egress_rule_scheme": EgressScheme,
    "ck_store_sync_state_last_error_code": StoreSyncError,
    "ck_store_package_version_status": StoreVersionStatus,
    "ck_store_package_version_risk": RiskLevel,
    "ck_store_package_version_revoked_reason": RevokeReason,
    "ck_tool_package_version_status": PackageVersionStatus,
    "ck_tool_package_version_risk": RiskLevel,
}
FOREIGN_KEYS = {
    "fk_tool_operation_tool_id_installed_tool": "CASCADE",
    "fk_tool_binding_tool_id_installed_tool": "RESTRICT",
    "fk_tool_binding_operation_binding_id_tool_binding": "CASCADE",
    "fk_tool_function_draft_tool_id_installed_tool": "CASCADE",
    "fk_tool_function_version_tool_id_installed_tool": "CASCADE",
    "fk_tool_package_version_tool_id_installed_tool": "CASCADE",
}
HASH = "a" * 64
OTHER_HASH = "b" * 64
ACTOR = "usr_admin"
DEFAULT_GRANT = {"subject_type": "everyone", "subject_id": "*", "level": 2}


# ================================================================ 迁移 0011–0014


def _selector_run[T](original: Callable[..., T]) -> Callable[..., T]:
    def run(main: Coroutine[Any, Any, Any], *, debug: bool | None = None, **kwargs: Any) -> T:
        kwargs.setdefault("loop_factory", asyncio.SelectorEventLoop)
        return original(main, debug=debug, **kwargs)

    return run


@contextmanager
def _fresh_database(pg_url: str, prefix: str) -> Iterator[str]:
    """同一容器里另建一个空库，用完删掉。"""
    name = f"{prefix}_{uuid.uuid4().hex[:12]}"
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield make_url(pg_url).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@contextmanager
def _sync_engine(url: str) -> Iterator[Engine]:
    engine = create_engine(url, poolclass=NullPool)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def engine(pg_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """迁移用的空库。"""
    with _fresh_database(pg_url, "toolhub_migration") as url:
        monkeypatch.setenv("DATABASE_URL", url)
        monkeypatch.setattr(asyncio, "run", _selector_run(asyncio.run))
        with _sync_engine(url) as sync_engine:
            yield sync_engine


@pytest.fixture
def metadata_engine(pg_url: str) -> Iterator[Engine]:
    """按 ORM 元数据只建这些表的空库，和迁移出来的逐条对比。"""
    with _fresh_database(pg_url, "toolhub_metadata") as url, _sync_engine(url) as sync_engine:
        Base.metadata.create_all(sync_engine, tables=[Base.metadata.tables[n] for n in TABLES])
        yield sync_engine


@pytest.fixture
def alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


def _only_ours(name: str | None, type_: str, *_args: Any) -> bool:
    return type_ != "table" or name in TABLES


def _schema_diff(engine: Engine) -> list[Any]:
    with engine.connect() as conn:
        context = MigrationContext.configure(
            conn,
            opts={
                "compare_type": True,
                "compare_server_default": True,
                "include_name": _only_ours,
                "include_object": lambda obj, name, type_, *rest: _only_ours(name, type_),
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


def _check_literals(conn: Connection, name: str) -> set[str]:
    definition = conn.execute(
        text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = :name"),
        {"name": name},
    ).scalar_one()
    return set(re.findall(r"'([^']*)'", str(definition)))


def _our_tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names()) & TABLES


_DEFINITIONS_SQL = {
    "constraints": (
        "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid::regclass::text = ANY(:tables)"
    ),
    "indexes": (
        "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE tablename = ANY(:tables)"
    ),
    "columns": (
        "SELECT table_name, column_name, concat_ws(' ', data_type, character_maximum_length, "
        "is_nullable, column_default) FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = ANY(:tables)"
    ),
}


def _definitions(engine: Engine) -> dict[str, dict[tuple[str, str], str]]:
    """约束、索引、列在库里的完整定义：CHECK 表达式、部分索引的条件、默认值都在里面。"""
    tables = sorted(TABLES)
    with engine.connect() as conn:
        return {
            kind: {(row[0], row[1]): row[2] for row in conn.execute(text(sql), {"tables": tables})}
            for kind, sql in _DEFINITIONS_SQL.items()
        }


def test_upgrade_head_creates_tables_matching_models(
    alembic_config: Config, engine: Engine
) -> None:
    command.upgrade(alembic_config, "head")
    assert _our_tables(engine) == TABLES
    assert _schema_diff(engine) == []
    for name in sorted(TABLES):
        assert _database_names(engine, name) == _model_names(Base.metadata.tables[name]), name
    inspector = inspect(engine)
    rules = {
        str(fk["name"]): fk["options"].get("ondelete")
        for table in TABLES
        for fk in inspector.get_foreign_keys(table)
    }
    assert rules == FOREIGN_KEYS
    with engine.connect() as conn:
        for constraint, values in ENUM_CHECKS.items():
            assert _check_literals(conn, constraint) == {m.value for m in values}, constraint
        partial = conn.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = :name"),
            {"name": "ix_installed_tool_next_sync_at"},
        ).scalar_one()
    assert partial.endswith("(next_sync_at) WHERE ((status)::text = 'enabled'::text)")


def test_migration_matches_metadata_definitions(
    alembic_config: Config, engine: Engine, metadata_engine: Engine
) -> None:
    """compare_metadata 不比 CHECK 的表达式和索引条件：两边库里的定义逐条对比。"""
    command.upgrade(alembic_config, "head")
    migrated, expected = _definitions(engine), _definitions(metadata_engine)
    for kind in _DEFINITIONS_SQL:
        assert migrated[kind] == expected[kind], kind
    assert len(migrated["constraints"]) > len(TABLES) * 2


def _grants(engine: Engine) -> list[tuple[Any, ...]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT resource_type, resource_id, subject_type, subject_id, level "
                "FROM resource_grant ORDER BY resource_type, resource_id"
            )
        )
        return [tuple(row) for row in rows]


def test_downgrade_drops_tables_and_tool_grants(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    with engine.begin() as conn:
        for resource_type, resource_id in (("tool", "tool_a"), ("tool", "tool_b"), ("model", "m")):
            conn.execute(
                text(
                    "INSERT INTO resource_grant (resource_type, resource_id, subject_type, "
                    "subject_id, level) VALUES (:type, :id, 'everyone', '*', 2)"
                ),
                {"type": resource_type, "id": resource_id},
            )
    command.downgrade(alembic_config, PREVIOUS_REVISION)
    assert _our_tables(engine) == set()
    # 工具没了，它们的授权行一起删；别的资源的授权不动
    assert _grants(engine) == [("model", "m", "everyone", "*", 2)]
    command.upgrade(alembic_config, "head")
    assert _our_tables(engine) == TABLES
    assert _schema_diff(engine) == []


_STORE_TOOL_SQL = (
    "INSERT INTO installed_tool (id, name, type, source, status, auth_kind, auth_header_names, "
    "credential_mode, timeout_ms, max_concurrency, rate_limit_per_minute, sync_status, "
    "sync_warnings, sync_failures, created_by, config, secret_hints, required_config, package_id, "
    "package_version, sha256, manifest) VALUES (:id, :id, 'function', :source, 'disabled', 'none', "
    "'[]', 'shared', 30000, 10, 120, 'ok', '[]', 0, 'usr_admin', '{}', '{}', '[]', :package_id, "
    ":version, :sha256, CAST(:manifest AS jsonb))"
)
_STORE_TOOL = {
    "id": "tool_store",
    "source": "store",
    "package_id": f"com.example/{'x' * 64}",
    "version": "1.0.0",
    "sha256": HASH,
    "manifest": "{}",
}
_WRITTEN_TOOL = {
    "id": "tool_written",
    "source": "manual",
    "package_id": None,
    "version": None,
    "sha256": None,
    "manifest": None,
}


def _permissions(engine: Engine, role_id: str) -> set[str]:
    sql = "SELECT permission FROM role_permission WHERE role_id = :role"
    with engine.connect() as conn:
        return set(conn.execute(text(sql), {"role": role_id}).scalars())


def test_store_downgrade_removes_only_store_tools(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    with engine.begin() as conn:
        conn.execute(text(_STORE_TOOL_SQL), [_STORE_TOOL, _WRITTEN_TOOL])
        for tool in (_STORE_TOOL, _WRITTEN_TOOL):
            conn.execute(
                text(
                    "INSERT INTO tool_binding (id, agent_id, tool_id, alias, created_by, "
                    "require_confirmation, config_override, secret_hints) "
                    "VALUES (:id, :agent, :tool, 'x', 'usr_admin', false, '{}', '{}')"
                ),
                {"id": f"bind_{tool['id']}", "agent": uuid.uuid4(), "tool": tool["id"]},
            )
            conn.execute(
                text(
                    "INSERT INTO resource_grant (resource_type, resource_id, subject_type, "
                    "subject_id, level) VALUES ('tool', :id, 'everyone', '*', 2)"
                ),
                {"id": tool["id"]},
            )
    command.downgrade(alembic_config, FUNCTION_REVISION)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT id FROM installed_tool")).scalars().all() == [
            "tool_written"
        ]
        assert conn.execute(text("SELECT tool_id FROM tool_binding")).scalars().all() == [
            "tool_written"
        ]
    assert [row[1] for row in _grants(engine)] == ["tool_written"]
    assert "tool.install" not in _permissions(engine, "role_admin")


@pytest.mark.parametrize("keeps_manage", [True, False])
def test_install_permission_follows_tool_manage(
    alembic_config: Config, engine: Engine, *, keeps_manage: bool
) -> None:
    """管理员自己把「管理工具」从内置角色里去掉了的，升级不替他加上安装权。"""
    command.upgrade(alembic_config, FUNCTION_REVISION)
    if not keeps_manage:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM role_permission WHERE permission = 'tool.manage'"))
    command.upgrade(alembic_config, "head")
    assert ("tool.install" in _permissions(engine, "role_admin")) is keeps_manage
    assert "tool.install" not in _permissions(engine, "role_builder")


# ================================================================ 种子数据（后续批次复用）


def tool_row(**overrides: Any) -> InstalledToolTable:
    """一个合法的工具：bearer 认证、共享凭据；密文、提示随便填，这里不解密。"""
    values: dict[str, Any] = {
        "name": f"工具{uuid.uuid4().hex[:8]}",
        "server_origin": "https://mcp.example.com:443",
        "server_url_enc": "v1:enc-url",
        "server_url_hint": "https://mcp.example.com/mcp?…",
        "auth_kind": AuthKind.BEARER.value,
        "secret_enc": "v1:enc-secret",
        "secret_hint": "sk-…cdef",
        "created_by": ACTOR,
    }
    return InstalledToolTable(**(values | overrides))


def operation_row(tool_id: str, name: str, **overrides: Any) -> ToolOperationTable:
    """一个待复核的操作。"""
    values: dict[str, Any] = {
        "tool_id": tool_id,
        "name": name,
        "position": 0,
        "current_definition": {"name": name, "inputSchema": {"type": "object"}},
        "current_hash": HASH,
    }
    return ToolOperationTable(**(values | overrides))


def binding_row(
    tool_id: str, agent_id: uuid.UUID, alias: str, **overrides: Any
) -> ToolBindingTable:
    values: dict[str, Any] = {
        "agent_id": agent_id,
        "tool_id": tool_id,
        "alias": alias,
        "created_by": ACTOR,
    }
    return ToolBindingTable(**(values | overrides))


def credential_row(agent_id: uuid.UUID, name: str, **overrides: Any) -> HttpCredentialTable:
    values: dict[str, Any] = {
        "agent_id": agent_id,
        "name": name,
        "kind": HttpCredentialKind.BEARER.value,
        "secret_enc": "v1:enc-token",
        "secret_hint": "tok…1234",
        "allowed_origin": "https://api.example.com:443",
        "created_by": ACTOR,
    }
    return HttpCredentialTable(**(values | overrides))


def egress_row(host: str, **overrides: Any) -> EgressRuleTable:
    values: dict[str, Any] = {"host": host, "port": 443, "created_by": ACTOR}
    return EgressRuleTable(**(values | overrides))


def _quoted(constraint: str) -> str:
    """PostgreSQL 的报错给约束名加双引号：整名匹配，ck_x 不会误配 ck_x_hint。"""
    return re.escape(f'"{constraint}"')


async def _rejects(session: AsyncSession, constraint: str, *rows: object) -> None:
    """在保存点里写入，断言被这个约束挡住；保存点回滚后会话还能接着用。"""
    with pytest.raises(IntegrityError, match=_quoted(constraint)):
        async with session.begin_nested():
            session.add_all(rows)
            await session.flush()


async def _rejects_sql(session: AsyncSession, constraint: str, sql: str, **params: Any) -> None:
    with pytest.raises(IntegrityError, match=_quoted(constraint)):
        async with session.begin_nested():
            await session.execute(text(sql), params)


async def _count(session: AsyncSession, table: type[Base], **where: Any) -> int:
    stmt = select(func.count()).select_from(table)
    for column, value in where.items():
        stmt = stmt.where(getattr(table, column) == value)
    return int((await session.execute(stmt)).scalar_one())


# ================================================================ 约束


async def test_insert_fills_defaults(pg_session: AsyncSession) -> None:
    tool = tool_row()
    pg_session.add(tool)
    await pg_session.flush()
    operation = operation_row(tool.id, "search")
    binding = binding_row(tool.id, uuid.uuid4(), "crm")
    rule = egress_row("api.example.com")
    pg_session.add_all([operation, binding, rule])
    await pg_session.flush()

    assert tool.id.startswith("tool_")
    assert (tool.type, tool.source, tool.status, tool.credential_mode) == (
        "mcp",
        "manual",
        "enabled",
        "shared",
    )
    assert (tool.timeout_ms, tool.max_concurrency, tool.rate_limit_per_minute) == (30000, 10, 120)
    assert (tool.auth_header_names, tool.sync_warnings, tool.sync_failures) == ([], [], 0)
    assert (tool.sync_status, tool.version) == ("ok", 1)
    assert (operation.review_status, operation.enabled, operation.side_effect) == (
        "pending",
        True,
        True,
    )
    assert (operation.side_effect_source, operation.warnings) == ("annotation", [])
    assert binding.id.startswith("bind_")
    assert (binding.require_confirmation, binding.config_override) == (False, {})
    assert binding.rate_limit_per_minute is None
    assert (rule.id[:4], rule.scheme, rule.path_prefix, rule.enabled) == (
        "egr_",
        "https",
        "/",
        True,
    )


async def test_unique_constraints(pg_session: AsyncSession) -> None:
    tool = tool_row(name="工单系统")
    pg_session.add(tool)
    await pg_session.flush()
    agent, other_agent = uuid.uuid4(), uuid.uuid4()
    binding = binding_row(tool.id, agent, "crm")
    pg_session.add_all(
        [
            operation_row(tool.id, "search"),
            binding,
            binding_row(tool.id, other_agent, "crm"),
            credential_row(agent, "CRM"),
            credential_row(other_agent, "CRM"),
            egress_row("api.example.com"),
            egress_row("api.example.com", path_prefix="/v2/"),
            egress_row("api.example.com", port=8443),
            egress_row("api.example.com", scheme="http", port=443),
        ]
    )
    await pg_session.flush()
    pg_session.add(
        ToolBindingOperationTable(
            binding_id=binding.id, operation="search", agent_id=agent, function_name="crm_search"
        )
    )
    await pg_session.flush()

    await _rejects(pg_session, "uq_installed_tool_name", tool_row(name="工单系统"))
    await _rejects(pg_session, "uq_tool_operation_tool_name", operation_row(tool.id, "search"))
    await _rejects(pg_session, "uq_tool_binding_agent_alias", binding_row(tool.id, agent, "crm"))
    await _rejects(pg_session, "uq_http_credential_agent_name", credential_row(agent, "CRM"))
    await _rejects(pg_session, "uq_egress_rule_target", egress_row("api.example.com"))
    second = binding_row(tool.id, agent, "crm2")
    pg_session.add(second)
    await pg_session.flush()
    # 同一智能体里函数名不能重复，别的智能体可以
    await _rejects(
        pg_session,
        "uq_tool_binding_operation_agent_function",
        ToolBindingOperationTable(
            binding_id=second.id, operation="search", agent_id=agent, function_name="crm_search"
        ),
    )
    other_binding = binding_row(tool.id, other_agent, "crm3")
    pg_session.add(other_binding)
    await pg_session.flush()
    pg_session.add(
        ToolBindingOperationTable(
            binding_id=other_binding.id,
            operation="search",
            agent_id=other_agent,
            function_name="crm_search",
        )
    )
    await pg_session.flush()
    # 同一绑定里同一个操作只能启用一次（主键）。会话里已有同主键的对象，ORM 会先报错，所以直接写 SQL
    await _rejects_sql(
        pg_session,
        "pk_tool_binding_operation",
        "INSERT INTO tool_binding_operation (binding_id, operation, agent_id, function_name) "
        "VALUES (:binding, 'search', :agent, 'crm_search_2')",
        binding=binding.id,
        agent=agent,
    )


async def test_cascade_and_restrict(pg_session: AsyncSession) -> None:
    tool = tool_row()
    pg_session.add(tool)
    await pg_session.flush()
    agent = uuid.uuid4()
    binding = binding_row(tool.id, agent, "crm")
    pg_session.add_all(
        [
            operation_row(tool.id, "search"),
            operation_row(tool.id, "files.read", position=1),
            binding,
        ]
    )
    await pg_session.flush()
    pg_session.add(
        ToolBindingOperationTable(
            binding_id=binding.id, operation="search", agent_id=agent, function_name="crm_search"
        )
    )
    await pg_session.flush()
    tool_id, binding_id = tool.id, binding.id
    pg_session.expunge_all()

    # 有绑定的工具删不掉：服务层先删绑定（7.3）
    await _rejects_sql(
        pg_session,
        "fk_tool_binding_tool_id_installed_tool",
        "DELETE FROM installed_tool WHERE id = :id",
        id=tool_id,
    )
    await pg_session.execute(text("DELETE FROM tool_binding WHERE id = :id"), {"id": binding_id})
    assert await _count(pg_session, ToolBindingOperationTable, binding_id=binding_id) == 0
    assert await _count(pg_session, ToolOperationTable, tool_id=tool_id) == 2
    await pg_session.execute(text("DELETE FROM installed_tool WHERE id = :id"), {"id": tool_id})
    assert await _count(pg_session, ToolOperationTable, tool_id=tool_id) == 0


# 每条只违反一个约束（PostgreSQL 按名字的字母序检查，报第一个失败的）
_REJECTED_UPDATES: list[tuple[str, str]] = [
    ("UPDATE installed_tool SET type = 'package'", "ck_installed_tool_type"),
    ("UPDATE installed_tool SET source = 'npm'", "ck_installed_tool_source"),
    # 仓库来源的要带齐包的几列；后台注册的不能带，也不能是技能
    ("UPDATE installed_tool SET source = 'store'", "ck_installed_tool_store_tool"),
    ("UPDATE installed_tool SET package_id = 'com.example/x'", "ck_installed_tool_store_tool"),
    ("UPDATE installed_tool SET status = 'deleted'", "ck_installed_tool_status"),
    ("UPDATE installed_tool SET auth_kind = 'oauth'", "ck_installed_tool_auth_kind"),
    ("UPDATE installed_tool SET credential_mode = 'mixed'", "ck_installed_tool_credential_mode"),
    ("UPDATE installed_tool SET sync_status = 'syncing'", "ck_installed_tool_sync_status"),
    ("UPDATE installed_tool SET server_url_enc = NULL", "ck_installed_tool_mcp_server"),
    ("UPDATE installed_tool SET auth_kind = 'headers'", "ck_installed_tool_auth_header_names"),
    (
        "UPDATE installed_tool SET auth_header_names = '[\"X-Key\"]'",
        "ck_installed_tool_auth_header_names",
    ),
    ("UPDATE installed_tool SET auth_header_names = '{}'", "ck_installed_tool_auth_header_names"),
    (
        "UPDATE installed_tool SET auth_kind = 'headers', "
        'auth_header_names = \'["a", "b", "c", "d", "e", "f"]\'',
        "ck_installed_tool_auth_header_names",
    ),
    ("UPDATE installed_tool SET auth_kind = 'none'", "ck_installed_tool_secret"),
    ("UPDATE installed_tool SET secret_hint = NULL", "ck_installed_tool_secret_hint"),
    (
        "UPDATE installed_tool SET credential_mode = 'per_binding', auth_kind = 'none', "
        "secret_enc = NULL, secret_hint = NULL",
        "ck_installed_tool_credential_mode_auth",
    ),
    ("UPDATE installed_tool SET timeout_ms = 999", "ck_installed_tool_timeout_ms"),
    ("UPDATE installed_tool SET max_concurrency = 101", "ck_installed_tool_max_concurrency"),
    (
        "UPDATE installed_tool SET rate_limit_per_minute = 0",
        "ck_installed_tool_rate_limit_per_minute",
    ),
    ("UPDATE installed_tool SET sync_failures = -1", "ck_installed_tool_sync_failures"),
    ("UPDATE installed_tool SET sync_warnings = '{}'", "ck_installed_tool_sync_warnings"),
    ("UPDATE tool_operation SET name = '..'", "ck_tool_operation_name"),
    ("UPDATE tool_operation SET name = 'a b'", "ck_tool_operation_name"),
    ("UPDATE tool_operation SET review_status = 'stale'", "ck_tool_operation_review_status"),
    ("UPDATE tool_operation SET review_status = 'approved'", "ck_tool_operation_review"),
    (
        "UPDATE tool_operation SET review_status = 'approved', approved_hash = :other, "
        "approved_definition = '{}', approved_at = now()",
        "ck_tool_operation_review",
    ),
    (
        "UPDATE tool_operation SET review_status = 'changed', approved_hash = current_hash, "
        "approved_definition = '{}', approved_at = now()",
        "ck_tool_operation_review",
    ),
    ("UPDATE tool_operation SET approved_hash = current_hash", "ck_tool_operation_approved_pair"),
    (
        "UPDATE tool_operation SET side_effect_source = 'model'",
        "ck_tool_operation_side_effect_source",
    ),
    ("UPDATE tool_operation SET position = -1", "ck_tool_operation_position"),
    ("UPDATE tool_operation SET warnings = '{}'", "ck_tool_operation_warnings"),
    ("UPDATE tool_binding SET alias = 'Crm'", "ck_tool_binding_alias"),
    ("UPDATE tool_binding SET alias = 'crm_'", "ck_tool_binding_alias"),
    ("UPDATE tool_binding SET secret_enc = 'v1-enc'", "ck_tool_binding_secret_hint"),
    (
        "UPDATE tool_binding SET rate_limit_per_minute = 6001",
        "ck_tool_binding_rate_limit_per_minute",
    ),
    ("UPDATE tool_binding SET config_override = '[]'", "ck_tool_binding_config_override"),
    (
        "UPDATE tool_binding_operation SET function_name = '1crm'",
        "ck_tool_binding_operation_function_name",
    ),
    (
        "UPDATE tool_binding_operation SET function_name = 'crm-x'",
        "ck_tool_binding_operation_function_name",
    ),
    ("UPDATE http_credential SET kind = 'digest'", "ck_http_credential_kind"),
    ("UPDATE http_credential SET kind = 'header'", "ck_http_credential_header_name"),
    ("UPDATE http_credential SET header_name = 'X-Api-Key'", "ck_http_credential_header_name"),
    ("UPDATE egress_rule SET scheme = 'ftp'", "ck_egress_rule_scheme"),
    ("UPDATE egress_rule SET port = 65536", "ck_egress_rule_port"),
    ("UPDATE egress_rule SET path_prefix = 'api'", "ck_egress_rule_path_prefix"),
]

# 对照组：同样的写法，合法的取值都能写进去
_ACCEPTED_UPDATES: list[str] = [
    "UPDATE tool_operation SET review_status = 'approved', approved_hash = current_hash, "
    "approved_definition = current_definition, approved_at = now()",
    "UPDATE tool_operation SET current_hash = :other, review_status = 'changed'",
    "UPDATE tool_operation SET review_status = 'removed'",
    "UPDATE installed_tool SET auth_kind = 'headers', auth_header_names = '[\"X-Api-Key\"]'",
    "UPDATE installed_tool SET status = 'revoked', credential_mode = 'per_binding'",
    "UPDATE tool_binding SET rate_limit_per_minute = NULL, secret_enc = 'v1-enc', "
    "secret_hint = 'x…y'",
    "UPDATE http_credential SET kind = 'header', header_name = 'X-Api-Key'",
    "UPDATE egress_rule SET scheme = 'http', port = 80, path_prefix = '/v1/'",
]


async def _seed_one_of_each(session: AsyncSession) -> None:
    tool = tool_row()
    session.add(tool)
    await session.flush()
    agent = uuid.uuid4()
    binding = binding_row(tool.id, agent, "crm")
    session.add_all(
        [
            operation_row(tool.id, "search"),
            binding,
            credential_row(agent, "CRM"),
            egress_row("api.example.com"),
        ]
    )
    await session.flush()
    session.add(
        ToolBindingOperationTable(
            binding_id=binding.id, operation="search", agent_id=agent, function_name="crm_search"
        )
    )
    await session.flush()


async def test_check_constraints(pg_session: AsyncSession) -> None:
    await _seed_one_of_each(pg_session)
    for statement, constraint in _REJECTED_UPDATES:
        await _rejects_sql(pg_session, constraint, statement, other=OTHER_HASH)
    for statement in _ACCEPTED_UPDATES:
        async with pg_session.begin_nested():
            await pg_session.execute(text(statement), {"other": OTHER_HASH})


# ================================================================ 默认授权与解析器


async def _tool_grants(
    session: AsyncSession, tool_id: str
) -> list[tuple[str, str, int, str | None]]:
    stmt = select(ResourceGrantTable).where(
        ResourceGrantTable.resource_type == ResourceType.TOOL.value,
        ResourceGrantTable.resource_id == tool_id,
    )
    rows = (await session.execute(stmt)).scalars().all()
    return [(row.subject_type, row.subject_id, row.level, row.granted_by) for row in rows]


async def _seed_tool(factory: Factory, **overrides: Any) -> str:
    async with factory() as session:
        tool = tool_row(**overrides)
        session.add(tool)
        await session.commit()
        return tool.id


async def test_grant_everyone_use_and_delete_tool_grants(pg_session_factory: Factory) -> None:
    tool_id = await _seed_tool(pg_session_factory)
    other_id = await _seed_tool(pg_session_factory)
    async with pg_session_factory() as session:
        assert await grant_everyone_use(session, tool_id, granted_by=ACTOR) == DEFAULT_GRANT
        # 再授一次不重复：同一主体只有一行
        assert await grant_everyone_use(session, tool_id, granted_by=ACTOR) == DEFAULT_GRANT
        assert await grant_everyone_use(session, other_id, granted_by=None) == DEFAULT_GRANT
        await session.commit()

    async with pg_session_factory() as session:
        assert await _tool_grants(session, tool_id) == [("everyone", "*", 2, ACTOR)]
        # 授权行就是 IAM 判定用的那张表：没有任何权限码的人也能用
        levels = await SqlAlchemyIamStore(session).list_max_grant_levels(
            ResourceType.TOOL, [tool_id, other_id], (EVERYONE,)
        )
        assert levels == {tool_id: Level.USE, other_id: Level.USE}
        assert await delete_tool_grants(session, tool_id) == 1
        assert await delete_tool_grants(session, "tool_missing") == 0
        await session.commit()

    async with pg_session_factory() as session:
        assert await _tool_grants(session, tool_id) == []
        assert await _tool_grants(session, other_id) == [("everyone", "*", 2, None)]


async def test_grant_functions_follow_caller_transaction(pg_session_factory: Factory) -> None:
    """两个函数都不提交：调用方回滚，授权的增删一起回滚。"""
    tool_id = await _seed_tool(pg_session_factory)
    async with pg_session_factory() as session:
        await grant_everyone_use(session, tool_id, granted_by=ACTOR)
        await session.rollback()
    async with pg_session_factory() as session:
        assert await _tool_grants(session, tool_id) == []
        await grant_everyone_use(session, tool_id, granted_by=ACTOR)
        await session.commit()
    async with pg_session_factory() as session:
        assert await delete_tool_grants(session, tool_id) == 1
        await session.rollback()
    async with pg_session_factory() as session:
        assert await _tool_grants(session, tool_id) == [("everyone", "*", 2, ACTOR)]


async def test_resolver_reads_tool_names(pg_session: AsyncSession) -> None:
    enabled = tool_row(name="工单系统")
    revoked = tool_row(name="已吊销的", status=ToolStatus.REVOKED.value)
    pg_session.add_all([enabled, revoked])
    await pg_session.flush()
    resolver = ToolResolver(pg_session)
    assert await resolver.get_resource(enabled.id) == ResourceRef(
        ResourceType.TOOL, enabled.id, owner_id=None, name="工单系统"
    )
    revoked_ref = await resolver.get_resource(revoked.id)
    assert revoked_ref is not None
    assert revoked_ref.name == "已吊销的"
    for unknown in ("tool_missing", "", enabled.id.upper()):
        assert await resolver.get_resource(unknown) is None, unknown
