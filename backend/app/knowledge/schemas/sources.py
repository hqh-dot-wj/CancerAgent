"""多源导入接口（FAQ 问答对结构化直导、受控网页导入与刷新）的请求与响应模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field, field_validator

from app.core.schemas import BaseSchema
from app.iam.schemas.names import NAME_RULE, TEXT_RULE
from app.knowledge.schemas.documents import DocumentOut, FileName, ensure_utc_datetime
from app.knowledge.schemas.paragraphs import MAX_PARAGRAPH_CHARS, MAX_QUESTION_LENGTH

__all__ = ["FAQ_ITEMS_MAX", "FaqImportIn", "FaqItemIn", "WebImportIn", "WebRefreshOut"]

FAQ_ITEMS_MAX = 500
SIMILAR_QUESTIONS_MAX = 15
CATEGORY_MAX_LENGTH = 120
URL_MAX_LENGTH = 2048

FaqQuestion = Annotated[str, Field(min_length=1, max_length=MAX_QUESTION_LENGTH), TEXT_RULE]
FaqAnswer = Annotated[str, Field(min_length=1, max_length=MAX_PARAGRAPH_CHARS), TEXT_RULE]
FaqCategory = Annotated[str, Field(max_length=CATEGORY_MAX_LENGTH), NAME_RULE]


class FaqItemIn(BaseSchema):
    question: FaqQuestion
    similar_questions: list[FaqQuestion] = Field(
        default_factory=list, max_length=SIMILAR_QUESTIONS_MAX
    )
    answer: FaqAnswer
    category: FaqCategory | None = None


class FaqImportIn(BaseSchema):
    name: FileName
    items: list[FaqItemIn] = Field(min_length=1, max_length=FAQ_ITEMS_MAX)
    tags: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None

    @field_validator("expires_at")
    @classmethod
    def _utc_expires(cls, value: datetime | None) -> datetime | None:
        return ensure_utc_datetime(value)


class WebImportIn(BaseSchema):
    url: str = Field(min_length=8, max_length=URL_MAX_LENGTH)
    name: FileName | None = None
    tags: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None

    @field_validator("expires_at")
    @classmethod
    def _utc_expires(cls, value: datetime | None) -> datetime | None:
        return ensure_utc_datetime(value)


class WebRefreshOut(BaseSchema):
    document: DocumentOut
    changed: bool
