"""Alembic 异步迁移环境入口（在发布流水线单独执行，不在实例启动时执行）。"""

from __future__ import annotations

import asyncio
import importlib
import os
from logging.config import fileConfig
from typing import Any

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.core import audit as _audit_tables  # noqa: F401
from app.core import outbox as _outbox_tables  # noqa: F401
from app.core.database import Base
from app.iam import tables as _iam_tables  # noqa: F401
from app.model_hub import tables as _model_hub_tables  # noqa: F401

# 导入即把表注册进元数据
importlib.import_module("app.knowledge.tables")
importlib.import_module("app.agent.tables")
importlib.import_module("app.runtime.tables")
importlib.import_module("app.toolhub.tables")
importlib.import_module("app.toolhub.function_tables")
importlib.import_module("app.toolhub.store_tables")
importlib.import_module("app.toolhub.package_tables")
importlib.import_module("app.toolhub.skill_tables")
# 向量分区由应用按空间创建（app/knowledge/vectors/layout.py），不归迁移管
VECTOR_PARTITION_PREFIX = "kb_chunk_vector_s"

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _include_object(
    obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any
) -> bool:
    """autogenerate 时跳过库里的向量分区，否则每次都会生成删除它们的迁移。"""
    _ = (obj, compare_to)
    is_table = type_ == "table" and name is not None
    return not (reflected and is_table and str(name).startswith(VECTOR_PARTITION_PREFIX))


def _get_database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("运行 Alembic 迁移前必须设置环境变量 DATABASE_URL")
    return url


def run_migrations_offline() -> None:
    """离线模式生成 SQL 迁移脚本。"""
    context.configure(
        url=_get_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_object=_include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_object=_include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run_async_migrations() -> None:
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = _get_database_url()
    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    """在线模式执行数据库迁移。"""
    # psycopg 异步模式不支持 Windows 默认的 Proactor 事件循环；其他平台本来就是 Selector
    asyncio.run(_run_async_migrations(), loop_factory=asyncio.SelectorEventLoop)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
