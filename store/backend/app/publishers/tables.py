"""发布者、成员、邀请和命名空间四张表（docs/design/store-v1.md 4.3、4.4）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.columns import (
    EMAIL_MAX_LENGTH,
    NAME_MAX_LENGTH,
    NAMESPACE_MAX_LENGTH,
    SHA256_HEX_LENGTH,
    TimestampMixin,
    one_of,
)
from app.database import StoreBase
from app.enums import ActiveStatus, MemberRole, NamespaceStatus
from app.ids import ID_MAX_LENGTH, new_id, utcnow

PUBLISHER_ID_PREFIX = "pub"
INVITATION_ID_PREFIX = "inv"
PUBLISHER_NAME_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"
CHALLENGE_TOKEN_MAX_LENGTH = 64
ERROR_MAX_LENGTH = 200


class PublisherTable(StoreBase, TimestampMixin):
    """first_approved_at：第一次有版本通过人工审核的时间，为空就是新发布者。"""

    __tablename__ = "publisher"
    __table_args__ = (
        UniqueConstraint("name"),
        CheckConstraint(f"name ~ '{PUBLISHER_NAME_PATTERN}'", name="name"),
        CheckConstraint(one_of("status", ActiveStatus), name="status"),
    )

    id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), primary_key=True, default=lambda: new_id(PUBLISHER_ID_PREFIX)
    )
    name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH), nullable=False)
    display_name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ActiveStatus.ACTIVE.value
    )
    first_approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)


class PublisherMemberTable(StoreBase):
    """一个发布者账号只属于一个发布者：account_id 是主键。"""

    __tablename__ = "publisher_member"
    __table_args__ = (
        CheckConstraint(one_of("role", MemberRole), name="role"),
        Index("ix_publisher_member_publisher_id", "publisher_id"),
    )

    account_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("store_account.id", ondelete="CASCADE"), primary_key=True
    )
    publisher_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("publisher.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class PublisherInvitationTable(StoreBase):
    __tablename__ = "publisher_invitation"
    __table_args__ = (
        UniqueConstraint("token_hash"),
        CheckConstraint(one_of("role", MemberRole), name="role"),
        CheckConstraint("email = lower(email)", name="email_lower"),
        Index("ix_publisher_invitation_publisher_id", "publisher_id"),
    )

    id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), primary_key=True, default=lambda: new_id(INVITATION_ID_PREFIX)
    )
    publisher_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("publisher.id", ondelete="CASCADE"), nullable=False
    )
    email: Mapped[str] = mapped_column(String(EMAIL_MAX_LENGTH), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(CHAR(SHA256_HEX_LENGTH), nullable=False)
    created_by: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_by: Mapped[str | None] = mapped_column(String(ID_MAX_LENGTH), nullable=True)


class NamespaceTable(StoreBase):
    """申领后到 expires_at 还没验证就失效，别的发布者可以重新申领（改写这一行）。

    token 不是凭据：它要公开写进 DNS，所以明文存。
    """

    __tablename__ = "namespace"
    __table_args__ = (
        CheckConstraint(one_of("status", NamespaceStatus), name="status"),
        CheckConstraint("status <> 'verified' OR verified_at IS NOT NULL", name="verified_at"),
        Index("ix_namespace_publisher_id", "publisher_id"),
    )

    name: Mapped[str] = mapped_column(String(NAMESPACE_MAX_LENGTH), primary_key=True)
    publisher_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("publisher.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=NamespaceStatus.PENDING.value
    )
    token: Mapped[str] = mapped_column(String(CHALLENGE_TOKEN_MAX_LENGTH), nullable=False)
    claimed_by: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)
    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 最近一次验证：什么时候查的、为什么没通过
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(ERROR_MAX_LENGTH), nullable=True)
