"""零命中与低分待优化问题回流池的请求与响应模型（docs/design/knowledge-v2.md 第 1.4、2.4 节）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field

from app.core.schemas import BaseSchema
from app.iam.schemas.names import TEXT_RULE
from app.knowledge.enums import MissedQuerySource, MissedQueryStatus
from app.knowledge.schemas.retrieval import QUERY_MAX_LENGTH
from app.knowledge.tables import MissedQueryTable

__all__ = ["MissedQueryOut", "MissedQueryRecordIn", "MissedQueryUpdateIn"]

QueryText = Annotated[str, Field(min_length=1, max_length=QUERY_MAX_LENGTH), TEXT_RULE]


class MissedQueryRecordIn(BaseSchema):
    query: QueryText
    hit_count: int = Field(0, ge=0, le=100)
    top_score: float | None = None
    source: MissedQuerySource = MissedQuerySource.HIT_TEST


class MissedQueryUpdateIn(BaseSchema):
    status: MissedQueryStatus


class MissedQueryOut(BaseSchema):
    id: str
    query_text: str
    source: MissedQuerySource
    status: MissedQueryStatus
    hit_count: int
    top_score: float | None
    occurrences: int
    last_seen_at: datetime
    created_at: datetime

    @classmethod
    def from_row(cls, row: MissedQueryTable) -> MissedQueryOut:
        return cls(
            id=str(row.id),
            query_text=row.query_text,
            source=MissedQuerySource(row.source),
            status=MissedQueryStatus(row.status),
            hit_count=row.hit_count,
            top_score=row.top_score,
            occurrences=row.occurrences,
            last_seen_at=row.last_seen_at,
            created_at=row.created_at,
        )
