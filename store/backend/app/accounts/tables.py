"""账号、会话和一次性链接三张表（docs/design/store-v1.md 4.2、4.4）。

会话 id 和链接的令牌只存 SHA-256；TOTP 密钥用 app/crypto.py 的 SecretBox 加密，AAD 是账号 ID。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.columns import (
    EMAIL_MAX_LENGTH,
    NAME_MAX_LENGTH,
    SHA256_HEX_LENGTH,
    TimestampMixin,
    one_of,
)
from app.database import StoreBase
from app.enums import AccountKind, ActiveStatus, LinkPurpose, StaffRole
from app.ids import ID_MAX_LENGTH, new_id, utcnow

ACCOUNT_ID_PREFIX = "acc"


class StoreAccountTable(StoreBase, TimestampMixin):
    """email 存小写。password_hash 为空：建好了还没设密码，不能登录。"""

    __tablename__ = "store_account"
    __table_args__ = (
        UniqueConstraint("email"),
        CheckConstraint(one_of("kind", AccountKind), name="kind"),
        CheckConstraint(
            f"staff_role IS NULL OR {one_of('staff_role', StaffRole)}", name="staff_role"
        ),
        CheckConstraint("(kind = 'staff') = (staff_role IS NOT NULL)", name="staff_role_kind"),
        CheckConstraint(one_of("status", ActiveStatus), name="status"),
        CheckConstraint("NOT disabled_by_staff OR status = 'disabled'", name="disabled_by_staff"),
        CheckConstraint("email = lower(email)", name="email_lower"),
        CheckConstraint("failed_logins >= 0", name="failed_logins"),
    )

    id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), primary_key=True, default=lambda: new_id(ACCOUNT_ID_PREFIX)
    )
    email: Mapped[str] = mapped_column(String(EMAIL_MAX_LENGTH), nullable=False)
    display_name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    staff_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ActiveStatus.ACTIVE.value
    )
    # 管理员停用的才是真。负责人移除成员也会停用账号，但不动这一列：管理员停用的，
    # 负责人不能靠「移除再邀请」恢复
    disabled_by_staff: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    # secret 不为空就是绑定了。绑定、换绑时新密钥先放 pending，验过一次验证码才换过来，
    # 换绑中途放弃不影响旧的。last_step 防止同一个验证码用两次
    totp_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    totp_pending_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    failed_logins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StoreSessionTable(StoreBase):
    __tablename__ = "store_session"
    __table_args__ = (Index("ix_store_session_account_id", "account_id"),)

    id_hash: Mapped[str] = mapped_column(CHAR(SHA256_HEX_LENGTH), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("store_account.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AccountLinkTable(StoreBase):
    """设置密码、重置密码的一次性链接，由运维命令生成。发布者的邀请在 publisher_invitation。"""

    __tablename__ = "account_link"
    __table_args__ = (
        CheckConstraint(one_of("purpose", LinkPurpose), name="purpose"),
        Index("ix_account_link_account_id", "account_id"),
    )

    token_hash: Mapped[str] = mapped_column(CHAR(SHA256_HEX_LENGTH), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("store_account.id", ondelete="CASCADE"), nullable=False
    )
    purpose: Mapped[str] = mapped_column(String(16), nullable=False)
    # 设好新密码时连两步验证一起重置；在那之前账号不变，登录、换绑照样要旧的验证码
    resets_totp: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 用链接绑定的新密钥放在链接上，不和登录以后换绑的混用：不然拿着链接又登录着的人，
    # 不设新密码、不用旧的验证码就能换掉验证器
    totp_pending_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
