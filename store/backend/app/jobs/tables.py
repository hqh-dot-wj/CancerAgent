"""后台任务表（docs/design/store-v1.md 4.1、4.4）。取任务用 FOR UPDATE SKIP LOCKED。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.columns import NOTE_MAX_LENGTH, TimestampMixin, one_of
from app.database import StoreBase
from app.enums import JobKind, JobStatus
from app.ids import utcnow

DEDUP_KEY_MAX_LENGTH = 200


class JobTable(StoreBase, TimestampMixin):
    """priority 小的先跑。dedup_key 相同、还在排队的任务只留一个：发布元数据的任务会合并处理
    全部变动，排着一个就够了。lease_until 过了还是 running 的，说明 worker 中途退出，重新取。

    attempts 是跑过的总次数，只增不减，也用来认任务在谁手里。重试的次数从 retry_from 之后数：排着的
    任务并进新的变动时，它改成当时的 attempts，新的变动不会只剩几次机会。
    """

    __tablename__ = "job"
    __table_args__ = (
        CheckConstraint(one_of("kind", JobKind), name="kind"),
        CheckConstraint(one_of("status", JobStatus), name="status"),
        CheckConstraint("attempts >= 0", name="attempts"),
        CheckConstraint("retry_from BETWEEN 0 AND attempts", name="retry_from"),
        CheckConstraint("(status = 'running') = (lease_until IS NOT NULL)", name="lease"),
        Index(
            "uq_job_queued_dedup",
            "kind",
            "dedup_key",
            unique=True,
            postgresql_where=text("status = 'queued'"),
        ),
        Index(
            "ix_job_due",
            "priority",
            "run_at",
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    dedup_key: Mapped[str] = mapped_column(String(DEDUP_KEY_MAX_LENGTH), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=JobStatus.QUEUED.value)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retry_from: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(NOTE_MAX_LENGTH), nullable=True)
