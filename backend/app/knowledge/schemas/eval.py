"""评测集与评测作业的请求与响应（docs/design/knowledge-v1.md 第 2.7、2.9、8.5、11.4 节）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import Field, field_validator

from app.core.schemas import BaseSchema
from app.knowledge.enums import (
    ACTIVE_EVAL_RUN_STATUSES,
    FINISHED_EVAL_RUN_STATUSES,
    EvalRunStatus,
)
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.tables import EvalRunTable

__all__ = [
    "ACTIVE_EVAL_RUN_STATUSES",
    "FINISHED_EVAL_RUN_STATUSES",
    "CaseResultOut",
    "EvalCaseIn",
    "EvalCaseOut",
    "EvalMetricsOut",
    "EvalReportOut",
    "EvalRunBriefOut",
    "EvalRunIn",
    "EvalRunOut",
    "EvalRunStatus",
    "ExpectedParagraphOut",
]

QUESTION_MAX_LENGTH = 500
MAX_EXPECTED_PARAGRAPHS = 20


class EvalCaseIn(BaseSchema):
    question: str = Field(min_length=1, max_length=QUESTION_MAX_LENGTH)
    expected_paragraph_ids: list[uuid.UUID] = Field(
        min_length=1, max_length=MAX_EXPECTED_PARAGRAPHS
    )

    @field_validator("expected_paragraph_ids")
    @classmethod
    def _dedupe(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        """重复的段落 id 只算一个：Recall 的分母是期望段落数。"""
        return list(dict.fromkeys(value))


class ExpectedParagraphOut(BaseSchema):
    """期望段落的展示信息（knowledge-admin-v2.md 第 3.6 节）：用例列表显示内容，不显示 id。"""

    id: str
    document_id: str
    document_name: str
    title_path: list[str]
    snippet: str


class EvalCaseOut(BaseSchema):
    """stale_paragraph_ids 是已经失效的期望段落（重新分块、文档删除后旧 id 就不在了）。"""

    id: str
    question: str
    expected_paragraph_ids: list[str]
    stale_paragraph_ids: list[str]
    # 仍在服务的期望段落；失效的只在 stale_paragraph_ids 里。骨架阶段为空，K-B3 批量查出来填
    expected_paragraphs: list[ExpectedParagraphOut] = Field(default_factory=list)
    created_by: str
    created_at: datetime
    updated_at: datetime


class EvalRunIn(BaseSchema):
    options: RetrievalOptions | None = None


class CaseResultOut(BaseSchema):
    case_id: str
    recall_at_5: float
    reciprocal_rank: float
    vector_recall_at_5: float
    first_hit_rank: int | None
    retrieved_paragraph_ids: list[str]
    errors: list[str]


class EvalMetricsOut(BaseSchema):
    """作业列表里每条只带这些指标；完整报告在详情里。"""

    space_id: int
    case_count: int
    evaluated_count: int
    recall_at_5: float
    mrr: float
    vector_recall_at_5: float


class EvalReportOut(EvalMetricsOut):
    """和写进知识库 last_eval 的内容相同；ran_by 是提交评测的人。"""

    stale_case_ids: list[str]
    per_case: list[CaseResultOut]
    ran_at: datetime
    ran_by: str


def _run_fields(row: EvalRunTable) -> dict[str, Any]:
    """主键对外按字符串返回；租约是 worker 的内部状态，不返回。指标只在成功时有。"""
    succeeded = row.status == EvalRunStatus.SUCCEEDED and row.report is not None
    return {
        "id": str(row.id),
        "status": EvalRunStatus(row.status),
        "attempts": row.attempts,
        "error_code": row.error_code,
        "metrics": EvalMetricsOut.model_validate(row.report) if succeeded else None,
        "requested_by": row.requested_by,
        "created_at": row.created_at,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
        "options": row.options,
    }


class EvalRunBriefOut(BaseSchema):
    """列表里的一条评测作业。

    error_code：EVAL_CASES_EMPTY（用例全部失效）、EVAL_FAILED（3 次都出错）、
    KNOWLEDGE_BASE_DELETING（执行时库已在删除）。
    """

    id: str
    status: EvalRunStatus
    attempts: int
    error_code: str | None
    metrics: EvalMetricsOut | None
    requested_by: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    # 提交时的检索参数覆盖值；列表上据此标出「自定义参数」（knowledge-admin-v2.md 第 3.6 节）
    options: RetrievalOptions | None = None

    @classmethod
    def from_row(cls, row: EvalRunTable) -> EvalRunBriefOut:
        return cls.model_validate(_run_fields(row))


class EvalRunOut(EvalRunBriefOut):
    """report 只在成功时有，含 per_case。"""

    report: EvalReportOut | None

    @classmethod
    def from_row(cls, row: EvalRunTable) -> EvalRunOut:
        fields = _run_fields(row)
        report = row.report if fields["metrics"] is not None else None
        return cls.model_validate(fields | {"report": report})
