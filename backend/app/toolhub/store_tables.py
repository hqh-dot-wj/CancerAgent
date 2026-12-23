"""仓库的同步状态、信任的元数据和目录四张表（docs/design/store-v1.md 6.3）。迁移 0013 建表。

目录两张表（store_package、store_package_version）每次同步整体替换，不和 installed_tool 建外键。
吊销的版本只来自吊销清单：它可能已经不在目录里，所以别的列可以为空，store_package 里也可以没有它。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.utils import utcnow
from app.toolhub.enums import RevokeReason, RiskLevel, StoreSyncError, StoreVersionStatus
from app.toolhub.tables import (
    DEFINITION_HASH_LENGTH,
    ERROR_MAX_LENGTH,
    NULLABLE_JSONB,
    PACKAGE_ID_MAX_LENGTH,
    PACKAGE_VERSION_MAX_LENGTH,
    enum_check,
)

SYNC_STATE_ID = "default"
DISPLAY_NAME_MAX_LENGTH = 64
SUMMARY_MAX_LENGTH = 200
TARGET_PATH_MAX_LENGTH = 512
REVOKE_NOTE_MAX_LENGTH = 500
PLATFORM_MAX_LENGTH = 200

_LISTED_CHECK = (
    "status = 'revoked' OR (risk IS NOT NULL AND permissions IS NOT NULL "
    "AND permissions_sha256 IS NOT NULL AND platform IS NOT NULL AND target_path IS NOT NULL "
    "AND length IS NOT NULL AND published_at IS NOT NULL)"
)


class StoreSyncStateTable(Base):
    """只有一行。expires_at 是信任的元数据里最早的过期时间，过了就不能安装和升级。"""

    __tablename__ = "store_sync_state"
    __table_args__ = (
        CheckConstraint(f"id = '{SYNC_STATE_ID}'", name="id"),
        CheckConstraint(
            f"last_error_code IS NULL OR {enum_check('last_error_code', StoreSyncError)}",
            name="last_error_code",
        ),
        CheckConstraint("consecutive_failures >= 0", name="consecutive_failures"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=SYNC_STATE_ID)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    timestamp_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    snapshot_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    targets_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    catalog_sha256: Mapped[str | None] = mapped_column(CHAR(DEFINITION_HASH_LENGTH), nullable=True)
    revocations_sha256: Mapped[str | None] = mapped_column(
        CHAR(DEFINITION_HASH_LENGTH), nullable=True
    )
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(String(ERROR_MAX_LENGTH), nullable=True)
    # 报过「太久没同步成功」的时间，恢复后清空（6.4）
    stale_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StoreTrustedMetadataTable(Base):
    """各顶层角色的元数据原文，下次同步写回临时目录给 ngclient 当本地缓存。"""

    __tablename__ = "store_trusted_metadata"
    __table_args__ = (
        CheckConstraint("role IN ('root', 'timestamp', 'snapshot', 'targets')", name="role"),
        CheckConstraint("version >= 1", name="version"),
    )

    role: Mapped[str] = mapped_column(String(16), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    body: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class StorePackageTable(Base):
    """latest_version 是最新的已发布正式版；只有预发布版时为空。"""

    __tablename__ = "store_package"
    __table_args__ = (
        CheckConstraint("type IN ('function', 'skill')", name="type"),
        Index("ix_store_package_updated_at", "updated_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(PACKAGE_ID_MAX_LENGTH), primary_key=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    display_name: Mapped[str] = mapped_column(String(DISPLAY_NAME_MAX_LENGTH), nullable=False)
    summary: Mapped[str] = mapped_column(String(SUMMARY_MAX_LENGTH), nullable=False)
    publisher_name: Mapped[str] = mapped_column(String(DISPLAY_NAME_MAX_LENGTH), nullable=False)
    publisher_display_name: Mapped[str] = mapped_column(
        String(DISPLAY_NAME_MAX_LENGTH), nullable=False
    )
    latest_version: Mapped[str | None] = mapped_column(
        String(PACKAGE_VERSION_MAX_LENGTH), nullable=True
    )
    # 最近一次发布版本的时间，目录按它倒序
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class StorePackageVersionTable(Base):
    """sha256、length 取自 targets 元数据，不取目录里的。"""

    __tablename__ = "store_package_version"
    __table_args__ = (
        CheckConstraint(enum_check("status", StoreVersionStatus), name="status"),
        CheckConstraint(f"risk IS NULL OR {enum_check('risk', RiskLevel)}", name="risk"),
        CheckConstraint(
            f"revoked_reason IS NULL OR {enum_check('revoked_reason', RevokeReason)}",
            name="revoked_reason",
        ),
        CheckConstraint(
            "(status = 'revoked') = (revoked_reason IS NOT NULL AND revoked_at IS NOT NULL)",
            name="revoked",
        ),
        CheckConstraint(_LISTED_CHECK, name="listed"),
        CheckConstraint("jsonb_typeof(runtime) = 'array'", name="runtime"),
    )

    package_id: Mapped[str] = mapped_column(String(PACKAGE_ID_MAX_LENGTH), primary_key=True)
    version: Mapped[str] = mapped_column(String(PACKAGE_VERSION_MAX_LENGTH), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    revoked_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    revoked_note: Mapped[str | None] = mapped_column(String(REVOKE_NOTE_MAX_LENGTH), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    risk: Mapped[str | None] = mapped_column(String(8), nullable=True)
    permissions: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSONB, nullable=True)
    permissions_sha256: Mapped[str | None] = mapped_column(
        CHAR(DEFINITION_HASH_LENGTH), nullable=True
    )
    platform: Mapped[str | None] = mapped_column(String(PLATFORM_MAX_LENGTH), nullable=True)
    runtime: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    target_path: Mapped[str | None] = mapped_column(String(TARGET_PATH_MAX_LENGTH), nullable=True)
    length: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sha256: Mapped[str] = mapped_column(CHAR(DEFINITION_HASH_LENGTH), nullable=False)
    readme_path: Mapped[str | None] = mapped_column(String(TARGET_PATH_MAX_LENGTH), nullable=True)
    icon_path: Mapped[str | None] = mapped_column(String(TARGET_PATH_MAX_LENGTH), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
