"""审核和吊销接口的请求和响应（docs/design/store-v1.md 4.7、4.8）。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from app.columns import COMMENT_MAX_LENGTH, NOTE_MAX_LENGTH
from app.enums import ReviewReason, RevokeReason, RiskLevel
from app.packages.schemas import ClaimOut
from app.schemas import PackageRef

_NUL = "\x00"


def _reject_nul(text: str) -> str:
    """PostgreSQL 的文本存不了 NUL。"""
    if _NUL in text:
        raise ValueError("不能有空字符")
    return text


Comment = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=COMMENT_MAX_LENGTH),
    AfterValidator(_reject_nul),
]
Note = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=NOTE_MAX_LENGTH),
    AfterValidator(_reject_nul),
]


class ChecklistItem(StrEnum):
    """通过之前要逐项勾选的审核清单（4.7），文案在 store-web。"""

    ALL_FILES_READ = "all_files_read"
    NO_HOSTILE_INSTRUCTIONS = "no_hostile_instructions"
    CODE_MATCHES_DESCRIPTION = "code_matches_description"
    DOMAINS_DECLARED = "domains_declared"
    NO_HARDCODED_SECRETS = "no_hardcoded_secrets"
    SIDE_EFFECTS_DECLARED = "side_effects_declared"


class ReviewQueueItem(BaseModel):
    version_id: str
    version: str
    package: PackageRef
    risk: RiskLevel
    reasons: list[ReviewReason]
    uploaded_at: datetime
    claim: ClaimOut | None


class ApproveRequest(BaseModel):
    """checklist 少一项就 400 CHECKLIST_INCOMPLETE。"""

    checklist: list[ChecklistItem] = Field(max_length=len(ChecklistItem))
    comment: Comment | None = None


class RejectRequest(BaseModel):
    comment: Comment


class RevokeRequest(BaseModel):
    """note 会显示在平台的工具页上。"""

    reason: RevokeReason
    note: Note


class RevokeOut(BaseModel):
    versions: int = Field(description="提交吊销的版本数")
    rejected: int = Field(description="还没走完流程、直接驳回的版本数")
