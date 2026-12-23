"""一个工具保留的已安装版本（docs/design/store-v1.md 7.1）。迁移 0013 建表。

制品在对象存储里（键由 packages/archives.py 的 archive_object_key 算），只写一次；每次读出来都校验
sha256。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.utils import utcnow
from app.core.utils.ids import new_prefixed_id
from app.toolhub.enums import PackageVersionStatus, RiskLevel
from app.toolhub.tables import (
    DEFINITION_HASH_LENGTH,
    ID_MAX_LENGTH,
    NULLABLE_JSONB,
    PACKAGE_ID_MAX_LENGTH,
    PACKAGE_VERSION_MAX_LENGTH,
    enum_check,
)

PACKAGE_VERSION_ID_PREFIX = "pkv"
OBJECT_KEY_MAX_LENGTH = 512


class ToolPackageVersionTable(Base):
    """current 恰好一个（吊销的除外）；risk、permissions 是平台按下载的清单自己算的。

    skill 只有技能包有：{name, description, body, license, compatibility, metadata,
    allowed_tools, files: [{path, size, is_text}]}，files 的路径相对技能目录。
    """

    __tablename__ = "tool_package_version"
    __table_args__ = (
        UniqueConstraint("tool_id", "version", name="uq_tool_package_version_tool_version"),
        CheckConstraint(enum_check("status", PackageVersionStatus), name="status"),
        CheckConstraint(enum_check("risk", RiskLevel), name="risk"),
        CheckConstraint("size > 0", name="size"),
        Index(
            "uq_tool_package_version_current",
            "tool_id",
            unique=True,
            postgresql_where=text("status = 'current'"),
        ),
        # 同步后按包和版本号找被吊销的（6.5）
        Index("ix_tool_package_version_package", "package_id", "version"),
    )

    id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH),
        primary_key=True,
        default=lambda: new_prefixed_id(PACKAGE_VERSION_ID_PREFIX),
    )
    tool_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("installed_tool.id", ondelete="CASCADE"), nullable=False
    )
    package_id: Mapped[str] = mapped_column(String(PACKAGE_ID_MAX_LENGTH), nullable=False)
    version: Mapped[str] = mapped_column(String(PACKAGE_VERSION_MAX_LENGTH), nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR(DEFINITION_HASH_LENGTH), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    object_key: Mapped[str] = mapped_column(String(OBJECT_KEY_MAX_LENGTH), nullable=False)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    risk: Mapped[str] = mapped_column(String(8), nullable=False)
    permissions: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    permissions_sha256: Mapped[str] = mapped_column(CHAR(DEFINITION_HASH_LENGTH), nullable=False)
    skill: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSONB, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    installed_by: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)
    installed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
