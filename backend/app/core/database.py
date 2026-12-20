"""SQLAlchemy 2.x 异步引擎、会话工厂、通用表 Mixin（UUIDv7/软删除/乐观锁）与连通性探针。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, Integer, MetaData, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.config import Settings
from app.core.utils.ids import uuid7

# 统一约束命名，避免 Alembic 自动迁移生成无名约束导致跨环境回滚困难
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """所有业务模块表定义共享的 ORM 声明基类。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class UUIDPrimaryKeyMixin:
    """时间有序 UUIDv7 主键列 Mixin，提升 PostgreSQL B-Tree 写入局部性。"""

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid7,
    )


class TimestampMixin:
    """统一 UTC 创建/更新时间列 Mixin。"""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(tz=UTC),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(tz=UTC),
        onupdate=lambda: datetime.now(tz=UTC),
        server_default=func.now(),
    )


class SoftDeleteMixin:
    """软删除列 Mixin（配合 Worker 异步清理向量与对象存储）。"""

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        index=True,
    )

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def mark_deleted(self) -> None:
        self.deleted_at = datetime.now(tz=UTC)


class VersionedMixin:
    """整数乐观锁版本号 Mixin（可与 ETag / If-Match 协同防并发覆盖）。"""

    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class DatabaseManager:
    """管理异步引擎与 SessionFactory 生命周期，挂接在 app.state 上便于测试隔离。"""

    def __init__(self, settings: Settings) -> None:
        connect_args: dict[str, Any] = {}
        if settings.database_url.startswith("postgresql"):
            connect_args = {
                "connect_timeout": settings.db_connect_timeout_seconds,
                "options": f"-c statement_timeout={settings.db_statement_timeout_ms}",
            }
        self.engine: AsyncEngine = create_async_engine(
            settings.database_url,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_recycle=settings.db_pool_recycle_seconds,
            pool_pre_ping=True,
            echo=settings.db_echo,
            connect_args=connect_args,
        )
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

    async def session(self) -> AsyncIterator[AsyncSession]:
        """单次请求或用例的事务性会话生成器。"""
        async with self.session_factory() as db_session:
            try:
                yield db_session
                await db_session.commit()
            except Exception:
                await db_session.rollback()
                raise

    async def check_health(self, *, require_pgvector: bool = True) -> dict[str, object]:
        """探针检查：校验数据库连通性与 pgvector 扩展是否已启用。"""
        async with self.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            pgvector_version: str | None = None
            if require_pgvector:
                row = await conn.execute(
                    text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
                )
                pgvector_version = row.scalar_one_or_none()
                if pgvector_version is None:
                    raise RuntimeError("PostgreSQL 未安装或未启用 pgvector 扩展")
            return {"status": "ok", "pgvector": pgvector_version}

    async def dispose(self) -> None:
        await self.engine.dispose()
