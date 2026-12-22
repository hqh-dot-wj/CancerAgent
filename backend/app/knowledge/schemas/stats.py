"""知识库的用量读数（knowledge-admin-v2.md 第 3.1 节）。

数字来自模型中心的用量子门面，字段沿用它的 UsageTotalsOut（input_tokens、output_tokens、
cost_cny 等），前端两处读数用同一套字段名。0008 之前的流水没有 kb_id，统计从上线之后开始。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from app.model_hub.schemas.usage import UsageTotalsOut

__all__ = [
    "KB_USAGE_DAYS_DEFAULT",
    "KB_USAGE_DAYS_MAX",
    "KbUsageOut",
    "KbUsagePurposeOut",
]

KB_USAGE_DAYS_DEFAULT = 30
KB_USAGE_DAYS_MAX = 90


class KbUsagePurposeOut(UsageTotalsOut):
    """按用途的一行；purpose 取 model_hub UsagePurpose 的值，为空表示未标注。"""

    purpose: str | None = None


class KbUsageOut(UsageTotalsOut):
    since: datetime
    until: datetime
    by_purpose: list[KbUsagePurposeOut] = Field(default_factory=list)
