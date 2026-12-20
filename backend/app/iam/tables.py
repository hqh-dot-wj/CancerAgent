"""iam 模块 - SQLAlchemy 表定义。

- 用户软删除（保留历史操作人姓名），用户名只在未删除用户中唯一。
- 部门用闭包表 user_group_closure 存全部祖先-后代路径，授权与角色沿部门向下继承。
- role_binding / resource_grant 的主体 id 不加外键（多态），删除用户或部门时由服务层同事务清理。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, SoftDeleteMixin, TimestampMixin
from app.core.utils.ids import new_prefixed_id


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


class UserTable(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "app_user"
    __table_args__ = (
        Index(
            "uq_app_user_username_alive",
            "username",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_app_user_created_at_id", "created_at", "id"),
        CheckConstraint("status IN ('active', 'disabled')", name="status_valid"),
    )

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: new_prefixed_id("usr")
    )
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    password_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    failed_login_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="local")
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class UserGroupTable(Base, TimestampMixin):
    __tablename__ = "user_group"
    __table_args__ = (
        UniqueConstraint(
            "parent_id",
            "name",
            name="uq_user_group_parent_name",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: new_prefixed_id("grp")
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    parent_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("user_group.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="local")
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)


class UserGroupClosureTable(Base):
    """部门闭包：每条记录表示 ancestor 是 descendant 的上级（depth=0 为自身）。"""

    __tablename__ = "user_group_closure"

    ancestor_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("user_group.id", ondelete="CASCADE"), primary_key=True
    )
    descendant_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("user_group.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    depth: Mapped[int] = mapped_column(Integer, nullable=False)


class UserGroupMemberTable(Base):
    __tablename__ = "user_group_member"

    group_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("user_group.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class RoleTable(Base, TimestampMixin):
    __tablename__ = "role"

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True, default=lambda: new_prefixed_id("role")
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class RolePermissionTable(Base):
    __tablename__ = "role_permission"

    role_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("role.id", ondelete="CASCADE"), primary_key=True
    )
    permission: Mapped[str] = mapped_column(String(64), primary_key=True)


class RoleBindingTable(Base):
    __tablename__ = "role_binding"
    __table_args__ = (
        CheckConstraint("subject_type IN ('user', 'group')", name="subject_type_valid"),
        CheckConstraint(
            "role_id <> 'role_super_admin' OR subject_type = 'user'",
            name="super_admin_user_only",
        ),
        Index("ix_role_binding_subject", "subject_type", "subject_id"),
    )

    role_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("role.id", ondelete="CASCADE"), primary_key=True
    )
    subject_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    subject_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    granted_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class ResourceGrantTable(Base):
    """资源授权：同一资源上每个主体一行，level 取 1 查看 / 2 使用 / 3 编辑 / 4 管理。"""

    __tablename__ = "resource_grant"
    __table_args__ = (
        CheckConstraint("level BETWEEN 1 AND 4", name="level_range"),
        CheckConstraint("subject_type IN ('user', 'group', 'everyone')", name="subject_type_valid"),
        CheckConstraint(
            "subject_type <> 'everyone' OR subject_id = '*'", name="everyone_subject_id"
        ),
        Index("ix_resource_grant_subject", "subject_type", "subject_id", "resource_type"),
    )

    resource_type: Mapped[str] = mapped_column(String(32), primary_key=True)
    resource_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    subject_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    subject_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    granted_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
