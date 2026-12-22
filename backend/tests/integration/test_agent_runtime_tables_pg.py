"""迁移 0010 的集成测试：智能体与运行的四张表、版本禁止更新、模型的全员使用授权。

- upgrade head 后，四张表和 ORM 元数据无差异（compare_metadata），约束、索引名一致，
  枚举 CHECK 的取值和代码里的枚举一致，agent_version 上有禁止更新的触发器；
- 用 ORM 往迁移出来的库里插入智能体、版本、运行和步骤；更新版本被触发器拒绝；删运行时步骤跟着删；
- 正式运行必须有版本、不带调试字段，running 必须有心跳，枚举之外的取值被拒绝；
- 0009 升到 0010 时给已有的模型和路由补全员使用授权，已有的同一授权不动；
  降级删掉四张表、留下授权，再升级不报错；
- 按 ORM 元数据建表（集成夹具 pg_engine 的做法）：互相引用的外键能建能删，ORM 能写入。

写法同 test_knowledge_migration_pg.py：同一容器里另建空库，
Selector 事件循环驱动 env.py 的 asyncio.run。
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable, Coroutine, Iterator
from datetime import UTC, datetime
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
    inspect,
    make_url,
    select,
    text,
)
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.agent.enums import AgentKind, AgentStatus
from app.agent.tables import AgentTable, AgentVersionTable
from app.core.database import Base
from app.core.utils.ids import uuid7
from app.runtime.enums import DebugMode, RunStatus, StepStatus
from app.runtime.tables import RunStepTable, RunTable

pytestmark = pytest.mark.integration

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
PREVIOUS_REVISION = "20261222_0009"
REVISION = "20261222_0010"
TABLES = frozenset({"agent", "agent_version", "run", "run_step"})
VERSION_TRIGGER = "agent_version_immutable"
CURRENT_VERSION_FK = "fk_agent_current_version_id_agent_version"
IMMUTABLE_MESSAGE = "agent_version 发布后不可修改"
HASH = "0" * 64
ENUM_CHECKS: dict[str, type[StrEnum]] = {
    "ck_agent_kind": AgentKind,
    "ck_agent_status": AgentStatus,
    "ck_run_kind": AgentKind,
    "ck_run_status": RunStatus,
    "ck_run_debug_mode": DebugMode,
    "ck_run_step_status": StepStatus,
}


def _selector_run[T](original: Callable[..., T]) -> Callable[..., T]:
    def run(main: Coroutine[Any, Any, Any], *, debug: bool | None = None, **kwargs: Any) -> T:
        kwargs.setdefault("loop_factory", asyncio.SelectorEventLoop)
        return original(main, debug=debug, **kwargs)

    return run


@pytest.fixture
def migration_url(pg_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    name = f"agent_runtime_{uuid.uuid4().hex[:12]}"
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


def test_upgrade_head_matches_models(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    assert _our_tables(engine) == TABLES
    assert _schema_diff(engine) == []
    for name in sorted(TABLES):
        assert _database_names(engine, name) == _model_names(Base.metadata.tables[name]), name
    with engine.connect() as conn:
        for constraint, values in ENUM_CHECKS.items():
            assert _check_literals(conn, constraint) == {m.value for m in values}, constraint
        trigger = conn.execute(
            text(
                "SELECT tgtype FROM pg_trigger "
                "WHERE tgname = :name AND tgrelid = 'agent_version'::regclass"
            ),
            {"name": VERSION_TRIGGER},
        ).scalar_one()
        deferral = conn.execute(
            text("SELECT condeferrable, condeferred FROM pg_constraint WHERE conname = :name"),
            {"name": CURRENT_VERSION_FK},
        ).one()
    # tgtype 的位：1 行级，2 BEFORE，16 UPDATE；只拦更新，插入和删除照常
    assert trigger == 1 | 2 | 16
    # 只有当前版本的指针延迟到提交时检查，其余外键照常立即检查
    assert tuple(deferral) == (True, True)
    metadata_fk = next(iter(Base.metadata.tables["agent"].foreign_key_constraints))
    assert (metadata_fk.deferrable, metadata_fk.initially) == (True, "DEFERRED")


def _seed_published_agent(session: Session) -> tuple[AgentTable, AgentVersionTable]:
    """新建、发布一个智能体。发布按最直接的写法：加版本、改指针，同一次 flush。

    没有 relationship 时 ORM 按类名排顺序，会先 UPDATE agent 再 INSERT 版本：
    指针的外键延迟到提交时检查，这样写才不报错。
    """
    agent = AgentTable(
        name="售前助手",
        kind=AgentKind.CHAT.value,
        owner_id="usr_owner",
        draft={"dsl_version": 1, "kind": "chat", "nodes": [], "edges": []},
        draft_hash=HASH,
        draft_updated_by="usr_owner",
    )
    session.add(agent)
    session.flush()
    version = AgentVersionTable(
        id=uuid7(),
        agent_id=agent.id,
        version=1,
        snapshot={"dsl_version": 1, "kind": "chat"},
        graph_hash=HASH,
        published_by="usr_owner",
    )
    session.add(version)
    agent.current_version_id = version.id
    session.flush()
    return agent, version


def test_rows_immutable_version_and_step_cascade(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    now = datetime.now(tz=UTC)
    with Session(engine) as session:
        agent, version = _seed_published_agent(session)
        run = RunTable(
            agent_id=agent.id,
            agent_version_id=version.id,
            kind=AgentKind.CHAT.value,
            created_by="usr_caller",
            status=RunStatus.RUNNING.value,
            inputs={"query": "退货怎么办理？"},
            heartbeat_at=now,
            started_at=now,
        )
        session.add(run)
        session.flush()
        session.add_all(
            [
                RunStepTable(
                    run_id=run.id,
                    node_id="start",
                    node_type="start",
                    status=StepStatus.SUCCEEDED.value,
                ),
                RunStepTable(
                    run_id=run.id,
                    node_id="agent",
                    node_type="agent",
                    status=StepStatus.RUNNING.value,
                    input={"query": "退货怎么办理？"},
                ),
            ]
        )
        session.commit()
        agent_id, version_id, run_id = agent.id, version.id, run.id

    with engine.connect() as conn:
        agent_row = conn.execute(
            text(
                "SELECT status, description, draft_revision, current_version_id, "
                "draft_updated_at IS NOT NULL FROM agent WHERE id = :id"
            ),
            {"id": agent_id},
        ).one()
        version_row = conn.execute(
            text("SELECT version, note, published_at IS NOT NULL FROM agent_version")
        ).one()
        run_row = conn.execute(
            text("SELECT debug, state, usage, answer, outputs FROM run WHERE id = :id"),
            {"id": run_id},
        ).one()
        attempts = conn.execute(
            text("SELECT attempt FROM run_step WHERE run_id = :id ORDER BY started_at, node_id"),
            {"id": run_id},
        ).scalars()
        assert list(attempts) == [1, 1]
    assert tuple(agent_row) == (AgentStatus.ACTIVE.value, "", 1, version_id, True)
    assert tuple(version_row) == (1, "", True)
    assert tuple(run_row) == (False, {}, {}, None, None)

    for statement in (
        "UPDATE agent_version SET note = '改说明'",
        "UPDATE agent_version SET snapshot = '{}'::jsonb",
    ):
        with pytest.raises(DBAPIError, match=IMMUTABLE_MESSAGE), engine.begin() as conn:
            conn.execute(text(statement))
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM run WHERE id = :id"), {"id": run_id})
        steps = conn.execute(
            text("SELECT count(*) FROM run_step WHERE run_id = :id"), {"id": run_id}
        ).scalar_one()
    assert steps == 0


_INSERT_RUN_SQL = text(
    "INSERT INTO run (id, agent_id, agent_version_id, kind, debug, debug_session_id, debug_mode, "
    "created_by, status, heartbeat_at, inputs, state, usage) VALUES (:id, :agent_id, "
    ":agent_version_id, :kind, :debug, :debug_session_id, :debug_mode, 'usr_caller', :status, "
    ":heartbeat_at, '{}', '{}', '{}')"
)
_INSERT_STEP_SQL = text(
    "INSERT INTO run_step (id, run_id, node_id, node_type, iteration_index, attempt, status) "
    "VALUES (:id, :run_id, 'agent', 'agent', :iteration_index, :attempt, :status)"
)


def _debug_run(agent_id: uuid.UUID, **overrides: object) -> dict[str, object]:
    """一条合法的调试运行（排队中），按需覆盖字段。"""
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "agent_id": agent_id,
        "agent_version_id": None,
        "kind": "task",
        "debug": True,
        "debug_session_id": uuid.uuid4(),
        "debug_mode": "full",
        "status": "queued",
        "heartbeat_at": None,
    }
    return values | overrides


def _step(run_id: object, **overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "run_id": run_id,
        "iteration_index": None,
        "attempt": 1,
        "status": "running",
    }
    return values | overrides


def test_check_constraints_reject_bad_rows(alembic_config: Config, engine: Engine) -> None:
    command.upgrade(alembic_config, "head")
    with Session(engine) as session:
        agent, version = _seed_published_agent(session)
        session.commit()
        agent_id, version_id = agent.id, version.id
    unknown = uuid.UUID(int=1)
    formal: dict[str, object] = {
        "debug": False,
        "debug_session_id": None,
        "debug_mode": None,
        "agent_version_id": version_id,
        "status": "running",
        "heartbeat_at": datetime.now(tz=UTC),
    }
    # 对照组：同样的写法，合法的调试运行、正式运行和步骤都能写进去
    debug_run = _debug_run(agent_id)
    with engine.begin() as conn:
        conn.execute(_INSERT_RUN_SQL, debug_run)
        conn.execute(_INSERT_RUN_SQL, _debug_run(agent_id, **formal))
        conn.execute(_INSERT_STEP_SQL, _step(debug_run["id"], iteration_index=0, attempt=2))

    rejected_runs = [
        # 正式运行必须有版本，也不能带调试的字段
        (_debug_run(agent_id, **(formal | {"agent_version_id": None})), "ck_run_debug_fields"),
        (_debug_run(agent_id, **(formal | {"debug_mode": "full"})), "ck_run_debug_fields"),
        (_debug_run(agent_id, status="running"), "ck_run_running_heartbeat"),
        (_debug_run(agent_id, status="waiting"), "ck_run_status"),
        (_debug_run(agent_id, kind="workflow"), "ck_run_kind"),
        (_debug_run(agent_id, debug_mode="replay"), "ck_run_debug_mode"),
        (_debug_run(unknown), "fk_run_agent_id_agent"),
        (_debug_run(agent_id, agent_version_id=unknown), "fk_run_agent_version_id_agent_version"),
    ]
    for values, constraint in rejected_runs:
        with pytest.raises(IntegrityError, match=constraint), engine.begin() as conn:
            conn.execute(_INSERT_RUN_SQL, values)
    rejected_steps = [
        (_step(debug_run["id"], attempt=0), "ck_run_step_attempt"),
        (_step(debug_run["id"], iteration_index=-1), "ck_run_step_iteration_index"),
        (_step(debug_run["id"], status="done"), "ck_run_step_status"),
        (_step(unknown), "fk_run_step_run_id_run"),
    ]
    for values, constraint in rejected_steps:
        with pytest.raises(IntegrityError, match=constraint), engine.begin() as conn:
            conn.execute(_INSERT_STEP_SQL, values)
    for statement, constraint in (
        ("UPDATE agent SET draft_revision = 0", "ck_agent_draft_revision"),
        ("UPDATE agent SET kind = 'workflow'", "ck_agent_kind"),
        ("UPDATE agent SET current_version_id = gen_random_uuid()", "fk_agent_current_version_id"),
    ):
        with pytest.raises(IntegrityError, match=constraint), engine.begin() as conn:
            conn.execute(text(statement))


def _seed_model_hub(conn: Connection) -> tuple[str, str]:
    """0009 时的一个供应商、一个模型和一个路由。"""
    model_id, route_id = "mdl_test_chat", "mrt_test_default"
    conn.execute(
        text(
            "INSERT INTO provider (id, preset_key, name, hosting_type, data_residency, "
            "chat_protocol, dialect, auth_type, base_url, rate_limits) VALUES ('prv_test', "
            "'custom_openai', '测试供应商', 'cloud', 'cn', 'openai', 'standard', 'bearer', "
            "'https://llm.example.com/v1', '{}')"
        )
    )
    conn.execute(
        text(
            "INSERT INTO model (id, provider_id, category, model_name, display_name, "
            "capabilities, default_params, pricing, rate_limits, api_options) VALUES (:id, "
            "'prv_test', 'chat', 'test-chat', '测试模型', '[]', '{}', '{}', '{}', '{}')"
        ),
        {"id": model_id},
    )
    conn.execute(
        text(
            "INSERT INTO model_route (id, alias, category, primary_model_id, fallback_model_ids, "
            "max_data_residency) VALUES (:id, '@default/chat', 'chat', :model, '[]', 'overseas')"
        ),
        {"id": route_id, "model": model_id},
    )
    # 管理员之前已经给路由授过全员：迁移不改这一行
    conn.execute(
        text(
            "INSERT INTO resource_grant (resource_type, resource_id, subject_type, subject_id, "
            "level, granted_by) VALUES ('model', :id, 'everyone', '*', 2, 'usr_admin')"
        ),
        {"id": route_id},
    )
    return model_id, route_id


def _model_grants(engine: Engine) -> list[tuple[Any, ...]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT resource_id, subject_type, subject_id, level, granted_by "
                "FROM resource_grant WHERE resource_type = 'model' ORDER BY resource_id"
            )
        )
        return [tuple(row) for row in rows]


def test_backfills_everyone_use_grant_for_models_and_routes(
    alembic_config: Config, engine: Engine
) -> None:
    command.upgrade(alembic_config, PREVIOUS_REVISION)
    with engine.begin() as conn:
        model_id, route_id = _seed_model_hub(conn)
    command.upgrade(alembic_config, REVISION)
    expected = [
        (model_id, "everyone", "*", 2, None),
        (route_id, "everyone", "*", 2, "usr_admin"),
    ]
    assert _model_grants(engine) == expected

    # 降级删表不删授权：分不清哪些是迁移补的；再升级时已有的授权跳过，不报错
    command.downgrade(alembic_config, PREVIOUS_REVISION)
    assert _our_tables(engine) == set()
    with engine.connect() as conn:
        functions = conn.execute(
            text("SELECT count(*) FROM pg_proc WHERE proname = 'agent_version_reject_update'")
        ).scalar_one()
    assert functions == 0
    assert _model_grants(engine) == expected
    command.upgrade(alembic_config, "head")
    assert _model_grants(engine) == expected
    assert _schema_diff(engine) == []


async def test_metadata_schema_handles_mutual_foreign_keys(
    pg_engine: AsyncEngine, pg_session: AsyncSession
) -> None:
    """pg_engine 按元数据先 drop_all 再 create_all；这里再来一遍，验证互相引用的外键能删能建。"""
    async with pg_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    agent = AgentTable(
        name="任务助手",
        kind=AgentKind.TASK.value,
        owner_id="usr_owner",
        draft={"dsl_version": 1},
        draft_hash=HASH,
        draft_updated_by="usr_owner",
    )
    pg_session.add(agent)
    await pg_session.flush()
    version = AgentVersionTable(
        id=uuid7(),
        agent_id=agent.id,
        version=1,
        snapshot={},
        graph_hash=HASH,
        published_by="usr_owner",
    )
    pg_session.add(version)
    agent.current_version_id = version.id
    await pg_session.flush()
    run = RunTable(
        agent_id=agent.id,
        agent_version_id=version.id,
        kind=AgentKind.TASK.value,
        created_by="usr_caller",
        status=RunStatus.QUEUED.value,
    )
    pg_session.add(run)
    await pg_session.flush()
    stored = await pg_session.scalar(select(RunTable.status).where(RunTable.id == run.id))
    assert stored == RunStatus.QUEUED.value
    duplicate = AgentVersionTable(
        agent_id=agent.id, version=1, snapshot={}, graph_hash=HASH, published_by="usr_owner"
    )
    pg_session.add(duplicate)
    with pytest.raises(IntegrityError, match="uq_agent_version_agent_version"):
        await pg_session.flush()
