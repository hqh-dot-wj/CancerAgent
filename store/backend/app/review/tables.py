"""审核记录（docs/design/store-v1.md 4.4、4.7）。认领记在 package_version 上。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.columns import COMMENT_MAX_LENGTH, one_of
from app.database import StoreBase
from app.enums import ReviewDecision
from app.ids import ID_MAX_LENGTH, new_id, utcnow

REVIEW_ID_PREFIX = "rev"


class ReviewTable(StoreBase):
    """checklist 是勾选了的审核清单项（review/schemas.py 的 ChecklistItem）。"""

    __tablename__ = "review"
    __table_args__ = (
        CheckConstraint(one_of("decision", ReviewDecision), name="decision"),
        CheckConstraint("decision <> 'reject' OR comment IS NOT NULL", name="reject_comment"),
        CheckConstraint("jsonb_typeof(checklist) = 'array'", name="checklist"),
        Index("ix_review_version_id", "version_id"),
    )

    id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), primary_key=True, default=lambda: new_id(REVIEW_ID_PREFIX)
    )
    version_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("package_version.id", ondelete="CASCADE"), nullable=False
    )
    reviewer_id: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    comment: Mapped[str | None] = mapped_column(String(COMMENT_MAX_LENGTH), nullable=True)
    checklist: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
