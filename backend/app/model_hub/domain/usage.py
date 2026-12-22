"""用量查询的纯数据结构（docs/design/model-hub-v2.md 第 5 节）。

查询条件与聚合结果都在这里定义，仓储（usage_repo.py）和门面（admin/usage.py）共用，
对外的 Pydantic 响应在 schemas/usage.py。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

__all__ = [
    "UNLABELED_PURPOSE",
    "UsageGranularity",
    "UsageGroupBy",
    "UsageGroupData",
    "UsageGroupsData",
    "UsageQuery",
    "UsageRecordData",
    "UsageRecordPage",
    "UsageTotalsData",
    "UsageTrendPointData",
]

# 按用途筛选时用它表示「未标注」（purpose 为空的流水，含上线前的历史流水）
UNLABELED_PURPOSE = "none"


class UsageGroupBy(StrEnum):
    """用量分组维度。kb、user、credential 三项要 model.manage（第 5.3 节）。"""

    MODEL = "model"
    PROVIDER = "provider"
    ROUTE = "route"
    CATEGORY = "category"
    PURPOSE = "purpose"
    KB = "kb"
    USER = "user"
    CREDENTIAL = "credential"


class UsageGranularity(StrEnum):
    """趋势分桶粒度。"""

    DAY = "day"
    HOUR = "hour"


@dataclass(frozen=True, slots=True)
class UsageQuery:
    """一次用量查询的时间范围与等值筛选；字段为空表示不按它筛选。"""

    since: datetime
    until: datetime
    provider_id: str | None = None
    model_id: str | None = None
    requested_target: str | None = None
    category: str | None = None
    purpose: str | None = None
    credential_id: str | None = None
    kb_id: str | None = None
    document_id: str | None = None
    user_id: str | None = None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class UsageTotalsData:
    """一组流水的合计。延迟分位数只算成功的调用。"""

    calls: int = 0
    failed_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_input_tokens: int = 0
    cost_cny: float = 0.0
    unit_quantity: dict[str, float] = field(default_factory=dict)
    estimated_calls: int = 0
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None


@dataclass(frozen=True, slots=True)
class UsageGroupData:
    """分组的一行：key 为空表示未标注；名称由门面补。"""

    key: str | None
    totals: UsageTotalsData


@dataclass(frozen=True, slots=True)
class UsageGroupsData:
    """分组结果：items 已按费用、调用数降序截断，截掉的合并进 others。"""

    items: tuple[UsageGroupData, ...] = ()
    others: UsageTotalsData | None = None


@dataclass(frozen=True, slots=True)
class UsageTrendPointData:
    """趋势的一个桶；空桶也要有，数值为 0。"""

    bucket_start: datetime
    calls: int = 0
    failed_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_cny: float = 0.0


@dataclass(frozen=True, slots=True)
class UsageRecordData:
    """一条计量流水（明细）。"""

    id: str
    created_at: datetime
    provider_id: str | None
    model_id: str | None
    credential_id: str | None
    category: str
    purpose: str | None = None
    requested_target: str | None = None
    kb_id: str | None = None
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
    status: str = "ok"
    error_code: str | None = None
    estimated_usage: bool = False


@dataclass(frozen=True, slots=True)
class UsageRecordPage:
    """明细的一页，字段与 core.pagination.CursorPage 对应。"""

    items: tuple[UsageRecordData, ...] = ()
    next_cursor: str | None = None
    has_more: bool = False
    total: int | None = None
    total_capped: bool = False
