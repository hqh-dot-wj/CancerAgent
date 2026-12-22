"""段落在线治理与关联问题索引的请求、响应模型（docs/design/knowledge-v2.md 第 2.2 节）。"""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import Field, field_validator, model_validator

from app.core.schemas import BaseSchema
from app.iam.schemas.names import NAME_RULE, TEXT_RULE
from app.knowledge.schemas.bases import ModelRef

__all__ = [
    "MAX_PARAGRAPH_CHARS",
    "MAX_QUESTIONS_PER_BATCH",
    "MAX_QUESTION_LENGTH",
    "MAX_TITLE_DEPTH",
    "ParagraphCreateIn",
    "ParagraphQuestionOut",
    "ParagraphQuestionsAddIn",
    "ParagraphQuestionsGenerateIn",
    "ParagraphQuestionsGeneratedOut",
    "ParagraphUpdateIn",
]

MAX_PARAGRAPH_CHARS = 16000
MAX_TITLE_DEPTH = 8
MAX_TITLE_LENGTH = 200
MAX_QUESTION_LENGTH = 300
MAX_QUESTIONS_PER_BATCH = 20
MAX_GENERATE_COUNT = 8
DEFAULT_GENERATE_COUNT = 3

TitleItem = Annotated[str, Field(min_length=1, max_length=MAX_TITLE_LENGTH), NAME_RULE]
ParagraphText = Annotated[str, Field(max_length=MAX_PARAGRAPH_CHARS), TEXT_RULE]
RawQuestion = Annotated[str, Field(max_length=MAX_QUESTION_LENGTH), TEXT_RULE]


def _clean_titles(titles: list[str]) -> list[str]:
    return [item.strip() for item in titles if item.strip()]


class ParagraphCreateIn(BaseSchema):
    title_path: list[TitleItem] = Field(default_factory=list, max_length=MAX_TITLE_DEPTH)
    content: ParagraphText

    @field_validator("title_path")
    @classmethod
    def _strip_titles(cls, value: list[str]) -> list[str]:
        return _clean_titles(value)


class ParagraphUpdateIn(BaseSchema):
    """不传的字段不改；至少要传一个字段。"""

    title_path: list[TitleItem] | None = Field(default=None, max_length=MAX_TITLE_DEPTH)
    content: ParagraphText | None = None
    enabled: bool | None = None

    @field_validator("title_path")
    @classmethod
    def _strip_titles(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _clean_titles(value)

    @model_validator(mode="after")
    def _require_any(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("至少需要修改一个字段")
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(f"字段 {field_name} 不能为 null")
        return self


class ParagraphQuestionOut(BaseSchema):
    id: str
    paragraph_id: str
    question: str


class ParagraphQuestionsAddIn(BaseSchema):
    questions: list[RawQuestion] = Field(min_length=1, max_length=MAX_QUESTIONS_PER_BATCH)


class ParagraphQuestionsGenerateIn(BaseSchema):
    model_or_route: ModelRef | None = Field(
        None,
        description=(
            "生成用的对话模型或路由；为空时用知识库检索设置里的查询改写模型，"
            "都没有时 400 MODEL_TARGET_REQUIRED"
        ),
    )
    count: int = Field(DEFAULT_GENERATE_COUNT, ge=1, le=MAX_GENERATE_COUNT)
    save: bool = True


class ParagraphQuestionsGeneratedOut(BaseSchema):
    questions: list[str]
    saved: list[ParagraphQuestionOut] = Field(default_factory=list)
