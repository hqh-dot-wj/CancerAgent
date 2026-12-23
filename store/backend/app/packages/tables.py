"""包、版本和检查报告三张表（docs/design/store-v1.md 4.4、4.5）。

撤回、恢复、吊销都要等新的元数据发布出去才算数：接口只写 pending_status 和对应的几列，投递
publish_changes 任务；任务发布成功后把 status 改成 pending_status 并清空它（app/tuf）。
页面上 pending_status 不为空时显示「处理中」。

签名中的版本也能吊销（刚审核通过就发现了问题）：不上架，直接进吊销清单，所以吊销的版本可以没有
published_at。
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

from app.columns import (
    NAME_MAX_LENGTH,
    NOTE_MAX_LENGTH,
    NULLABLE_JSONB,
    OBJECT_KEY_MAX_LENGTH,
    PACKAGE_ID_MAX_LENGTH,
    SHA256_HEX_LENGTH,
    VERSION_MAX_LENGTH,
    TimestampMixin,
    one_of,
)
from app.database import StoreBase
from app.enums import CheckResult, PackageType, RevokeReason, RiskLevel, VersionStatus
from app.ids import ID_MAX_LENGTH, new_id, utcnow

VERSION_ID_PREFIX = "ver"
SUMMARY_MAX_LENGTH = 200
CHECKER_NAME_MAX_LENGTH = 32
_PENDING_CHECK = (
    "pending_status IS NULL "
    "OR (status = 'signing' AND pending_status = 'revoked') "
    "OR (status = 'published' AND pending_status IN ('withdrawn', 'revoked')) "
    "OR (status = 'withdrawn' AND pending_status IN ('published', 'revoked'))"
)
_REVOKED_CHECK = (
    "(status <> 'revoked' AND pending_status IS DISTINCT FROM 'revoked') "
    "OR (revoked_reason IS NOT NULL AND revoked_by IS NOT NULL)"
)
_PUBLISHED_CHECK = "status NOT IN ('published', 'withdrawn') OR published_at IS NOT NULL"


class PackageTable(StoreBase, TimestampMixin):
    """display_name、summary 取最近一次上传的清单；type 第一次上传时定下来，以后不能变。"""

    __tablename__ = "package"
    __table_args__ = (
        CheckConstraint(one_of("type", PackageType), name="type"),
        Index("ix_package_publisher_id", "publisher_id"),
    )

    id: Mapped[str] = mapped_column(String(PACKAGE_ID_MAX_LENGTH), primary_key=True)
    publisher_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("publisher.id", ondelete="RESTRICT"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    display_name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH), nullable=False)
    summary: Mapped[str] = mapped_column(String(SUMMARY_MAX_LENGTH), nullable=False)


class PackageVersionTable(StoreBase, TimestampMixin):
    """上传时只有制品和清单里的 id、version；manifest、risk、permissions 在检查通过结构这一项
    以后写入。被驳回的版本号可以重新上传，所以唯一约束不含 rejected。"""

    __tablename__ = "package_version"
    __table_args__ = (
        CheckConstraint(one_of("status", VersionStatus), name="status"),
        CheckConstraint(f"risk IS NULL OR {one_of('risk', RiskLevel)}", name="risk"),
        CheckConstraint(
            f"revoked_reason IS NULL OR {one_of('revoked_reason', RevokeReason)}",
            name="revoked_reason",
        ),
        CheckConstraint(_PENDING_CHECK, name="pending_status"),
        CheckConstraint(_REVOKED_CHECK, name="revoked"),
        CheckConstraint(_PUBLISHED_CHECK, name="published"),
        CheckConstraint(
            "status IN ('checking', 'rejected') OR (manifest IS NOT NULL AND risk IS NOT NULL "
            "AND permissions IS NOT NULL AND permissions_sha256 IS NOT NULL)",
            name="inspected",
        ),
        CheckConstraint("(claimed_by IS NULL) = (claimed_until IS NULL)", name="claim"),
        CheckConstraint("size > 0", name="size"),
        CheckConstraint("jsonb_typeof(review_reasons) = 'array'", name="review_reasons"),
        Index(
            "uq_package_version_live",
            "package_id",
            "version",
            unique=True,
            postgresql_where=text("status <> 'rejected'"),
        ),
        Index("ix_package_version_status", "status", "created_at"),
        # 一个包的全部上传、最近一次上传：上面的唯一索引不含被驳回的，用不上
        Index("ix_package_version_package_id", "package_id", "id"),
    )

    id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), primary_key=True, default=lambda: new_id(VERSION_ID_PREFIX)
    )
    package_id: Mapped[str] = mapped_column(
        String(PACKAGE_ID_MAX_LENGTH), ForeignKey("package.id", ondelete="RESTRICT"), nullable=False
    )
    version: Mapped[str] = mapped_column(String(VERSION_MAX_LENGTH), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=VersionStatus.CHECKING.value
    )
    pending_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    sha256: Mapped[str] = mapped_column(CHAR(SHA256_HEX_LENGTH), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    # 私有桶里的键（app/storage.py 的 upload_key）
    object_key: Mapped[str] = mapped_column(String(OBJECT_KEY_MAX_LENGTH), nullable=False)
    manifest: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSONB, nullable=True)
    risk: Mapped[str | None] = mapped_column(String(8), nullable=True)
    permissions: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSONB, nullable=True)
    permissions_sha256: Mapped[str | None] = mapped_column(CHAR(SHA256_HEX_LENGTH), nullable=True)
    # 要人工审核的原因（ReviewReason 的值），不用审核时为空数组
    review_reasons: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    claimed_by: Mapped[str | None] = mapped_column(String(ID_MAX_LENGTH), nullable=True)
    claimed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    uploaded_by: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    withdrawn_by: Mapped[str | None] = mapped_column(String(ID_MAX_LENGTH), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[str | None] = mapped_column(String(ID_MAX_LENGTH), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    revoked_note: Mapped[str | None] = mapped_column(String(NOTE_MAX_LENGTH), nullable=True)


class CheckReportTable(StoreBase):
    """每个版本每个检查器一行；重新检查时整体替换。findings 的每项见 checker/contracts.py。"""

    __tablename__ = "check_report"
    __table_args__ = (
        UniqueConstraint("version_id", "checker", name="uq_check_report_version_checker"),
        CheckConstraint(one_of("result", CheckResult), name="result"),
        CheckConstraint("jsonb_typeof(findings) = 'array'", name="findings"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("package_version.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    checker: Mapped[str] = mapped_column(String(CHECKER_NAME_MAX_LENGTH), nullable=False)
    checker_version: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH), nullable=False)
    result: Mapped[str] = mapped_column(String(16), nullable=False)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    finished_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
