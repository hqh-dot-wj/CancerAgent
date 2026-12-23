"""技能会话的工作区（docs/design/store-v1.md 10.1）。迁移 0014 建表。

一个会话是一个步骤的一次尝试，session_key 由运行时给。快照在对象存储里，一次脚本一份，表里只记
最新的一份；写新快照时按 seq 比对，两个进程不会互相覆盖。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.utils import utcnow
from app.toolhub.package_tables import OBJECT_KEY_MAX_LENGTH
from app.toolhub.tables import ID_MAX_LENGTH

SESSION_KEY_MAX_LENGTH = 64


class SkillWorkspaceTable(Base):
    """expires_at：每用一次往后推，比最长的等待时间多一天；运行结束后改成再留 24 小时。"""

    __tablename__ = "skill_workspace"
    __table_args__ = (
        CheckConstraint("seq >= 1", name="seq"),
        CheckConstraint("size >= 0 AND file_count >= 0", name="counts"),
        Index("ix_skill_workspace_run", "run_id"),
        Index("ix_skill_workspace_expires", "expires_at"),
    )

    session_key: Mapped[str] = mapped_column(String(SESSION_KEY_MAX_LENGTH), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    object_key: Mapped[str] = mapped_column(String(OBJECT_KEY_MAX_LENGTH), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    file_count: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
