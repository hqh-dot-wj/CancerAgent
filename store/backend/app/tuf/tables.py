"""签名元数据的历史（docs/design/store-v1.md 4.4、5.4）。每个角色的每个版本一行，只增不改。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.columns import one_of
from app.database import StoreBase
from app.enums import TufRole
from app.ids import utcnow


class TufMetadataTable(StoreBase):
    """body 是上传到公开桶的原样字节。published_at 为空：签好了还没上传完，重来时版本号照样加 1。"""

    __tablename__ = "tuf_metadata"
    __table_args__ = (
        CheckConstraint(one_of("role", TufRole), name="role"),
        CheckConstraint("version >= 1", name="version"),
    )

    role: Mapped[str] = mapped_column(String(16), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    body: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    signed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
