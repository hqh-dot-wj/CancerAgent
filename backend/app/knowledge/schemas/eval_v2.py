"""AI 抽样自动合成候选评测集与批量建用例模型（docs/design/knowledge-v2.md 第 2.4 节）。"""

from __future__ import annotations

from pydantic import Field

from app.core.schemas import BaseSchema
from app.knowledge.schemas.bases import ModelRef
from app.knowledge.schemas.eval import EvalCaseIn

__all__ = [
    "BATCH_CASES_MAX",
    "SYNTHESIZE_COUNT_DEFAULT",
    "SYNTHESIZE_COUNT_MAX",
    "EvalCasesBatchIn",
    "EvalSynthesizeIn",
    "EvalSynthesizeOut",
    "SynthesizedCaseOut",
]

SYNTHESIZE_COUNT_DEFAULT = 10
SYNTHESIZE_COUNT_MAX = 30
BATCH_CASES_MAX = 50


class EvalSynthesizeIn(BaseSchema):
    model_or_route: ModelRef
    count: int = Field(SYNTHESIZE_COUNT_DEFAULT, ge=1, le=SYNTHESIZE_COUNT_MAX)


class SynthesizedCaseOut(BaseSchema):
    question: str
    expected_paragraph_id: str
    document_id: str
    document_name: str
    title_path: list[str]
    snippet: str


class EvalSynthesizeOut(BaseSchema):
    candidates: list[SynthesizedCaseOut]


class EvalCasesBatchIn(BaseSchema):
    cases: list[EvalCaseIn] = Field(min_length=1, max_length=BATCH_CASES_MAX)
