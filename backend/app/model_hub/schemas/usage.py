"""用量接口的请求与响应（docs/design/model-hub-v2.md 第 5 节）。

查询参数用 Pydantic 模型、经 Query() 展开到 query string；时间范围的校验（since < until、
不超过 92 天、按小时不超过 7 天、时区合法）放在 admin/usage.py，好返回各自的错误码。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.core.schemas import BaseSchema
from app.model_hub.domain.enums import ModelCategory, UsagePurpose
from app.model_hub.domain.usage import UsageGranularity, UsageGroupBy

__all__ = [
    "DEFAULT_USAGE_TZ",
    "USAGE_DEFAULT_RANGE_DAYS",
    "USAGE_HOURLY_MAX_DAYS",
    "USAGE_MAX_RANGE_DAYS",
    "UsageGroupRowOut",
    "UsageGroupsOut",
    "UsageGroupsQueryIn",
    "UsageQueryIn",
    "UsageRecordOut",
    "UsageRecordsQueryIn",
    "UsageSummaryOut",
    "UsageTotalsOut",
    "UsageTrendOut",
    "UsageTrendPointOut",
    "UsageTrendQueryIn",
]

USAGE_DEFAULT_RANGE_DAYS = 7
USAGE_MAX_RANGE_DAYS = 92
USAGE_HOURLY_MAX_DAYS = 7
DEFAULT_USAGE_TZ = "Asia/Shanghai"
GROUPS_DEFAULT_LIMIT = 50
GROUPS_MAX_LIMIT = 200
RECORDS_DEFAULT_LIMIT = 20
RECORDS_MAX_LIMIT = 100

UsageStatus = Literal["ok", "error"]


class UsageQueryIn(BaseSchema):
    """通用筛选。since 默认 until − 7 天，until 默认当前时间。

    credential_id、kb_id、document_id、user_id 四项要 model.manage（第 5.3 节）。
    purpose 传 "none" 表示未标注。
    """

    since: datetime | None = None
    until: datetime | None = None
    provider_id: str | None = Field(default=None, max_length=64)
    model_id: str | None = Field(default=None, max_length=64)
    requested_target: str | None = Field(default=None, max_length=160)
    category: ModelCategory | None = None
    purpose: UsagePurpose | Literal["none"] | None = None
    status: UsageStatus | None = None
    credential_id: str | None = Field(default=None, max_length=64)
    kb_id: str | None = Field(default=None, max_length=64)
    document_id: str | None = Field(default=None, max_length=64)
    user_id: str | None = Field(default=None, max_length=64)


class UsageGroupsQueryIn(UsageQueryIn):
    group_by: UsageGroupBy
    limit: int = Field(default=GROUPS_DEFAULT_LIMIT, ge=1, le=GROUPS_MAX_LIMIT)


class UsageTrendQueryIn(UsageQueryIn):
    granularity: UsageGranularity = UsageGranularity.DAY
    tz: str = Field(default=DEFAULT_USAGE_TZ, max_length=64)


class UsageRecordsQueryIn(UsageQueryIn):
    cursor: str | None = Field(default=None, max_length=512)
    limit: int = Field(default=RECORDS_DEFAULT_LIMIT, ge=1, le=RECORDS_MAX_LIMIT)


class UsageTotalsOut(BaseSchema):
    calls: int
    failed_calls: int
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cached_input_tokens: int
    cost_cny: float
    # 非 Token 用量按计量单位合计，如 {"pages": 120}
    unit_quantity: dict[str, float] = Field(default_factory=dict)
    estimated_calls: int = 0
    # 只算成功的调用；没有成功调用时为空
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None


class UsageSummaryOut(UsageTotalsOut):
    since: datetime
    until: datetime


class UsageGroupRowOut(UsageTotalsOut):
    # 空表示未标注；label 是模型显示名、供应商名、「凭据标签 · 前缀」、库名，查不到时为空
    key: str | None = None
    label: str | None = None


class UsageGroupsOut(BaseSchema):
    group_by: UsageGroupBy
    items: list[UsageGroupRowOut]
    others: UsageTotalsOut | None = None


class UsageTrendPointOut(BaseSchema):
    bucket_start: datetime
    calls: int
    failed_calls: int
    input_tokens: int
    output_tokens: int
    cost_cny: float


class UsageTrendOut(BaseSchema):
    granularity: UsageGranularity
    tz: str
    points: list[UsageTrendPointOut]


class UsageRecordOut(BaseSchema):
    id: str
    created_at: datetime
    provider_id: str | None = None
    provider_name: str | None = None
    model_id: str | None = None
    model_label: str | None = None
    credential_id: str | None = None
    category: ModelCategory
    purpose: str | None = None
    requested_target: str | None = None
    kb_id: str | None = None
    # 知识库登记的库名，查不到时为空
    kb_name: str | None = None
    document_id: str | None = None
    user_id: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_input_tokens: int = 0
    billing_unit: str = "tokens"
    unit_quantity: float = 0.0
    cost_cny: float = 0.0
    latency_ms: float = 0.0
    ttft_ms: float | None = None
    transition: str = "direct"
    transition_reason: str | None = None
    status: UsageStatus = "ok"
    error_code: str | None = None
    estimated_usage: bool = False
