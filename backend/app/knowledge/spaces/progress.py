"""换模型的进度读数（knowledge-admin-v2.md 第 3.7 节）：速率、预计剩余、回填花费。

- 速率 = 已完成块数 ÷ 回填开始以来的分钟数，只在回填中给。回填开始时间是第一次进入回填的时间
  （backfill.claim 写入），之后校验发现缺口退回回填、失败后重试都不重置：速率按整段时间平均。
- 预计剩余 = （总块数 − 已完成）÷ 速率；总块数是发起时的估算，已完成超过它时记 0。
- 花费转调模型中心的用量汇总：这个库、用途 space_backfill，时间从发起到结束（未结束到现在）。
  同一个库同时只有一个未结束的迁移、前后迁移的时间不重叠，这段时间里的回填用量都属于它。
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from app.knowledge.enums import MIGRATION_FINISHED_STATUSES, MigrationStatus
from app.knowledge.ports import UsageReader
from app.knowledge.tables import SpaceMigrationTable
from app.model_hub.domain import UsagePurpose
from app.model_hub.domain.usage import UsageQuery

__all__ = ["BackfillPace", "backfill_cost", "backfill_pace", "cost_query", "open_migration_costs"]

SECONDS_PER_MINUTE = 60.0
# 回填刚开始的头一秒不给速率：分母太小，算出来的数没有意义
MIN_ELAPSED_SECONDS = 1.0
RATE_DIGITS = 1


@dataclass(frozen=True, slots=True)
class BackfillPace:
    """rate_per_minute：每分钟完成的块数；eta_seconds：预计还要多少秒。不在回填中时都为空。"""

    rate_per_minute: float | None = None
    eta_seconds: int | None = None


def backfill_pace(row: SpaceMigrationTable, now: datetime) -> BackfillPace:
    started = row.backfill_started_at
    if row.status != MigrationStatus.BACKFILLING.value or started is None:
        return BackfillPace()
    elapsed = (now - started).total_seconds()
    if elapsed < MIN_ELAPSED_SECONDS:
        return BackfillPace()
    rate = row.done_chunks / (elapsed / SECONDS_PER_MINUTE)
    if rate <= 0:
        return BackfillPace(rate_per_minute=0.0)
    remaining = max(row.total_chunks - row.done_chunks, 0)
    eta = math.ceil(remaining / rate * SECONDS_PER_MINUTE)
    return BackfillPace(rate_per_minute=round(rate, RATE_DIGITS), eta_seconds=eta)


def cost_query(row: SpaceMigrationTable, now: datetime) -> UsageQuery:
    return UsageQuery(
        since=row.created_at,
        until=row.finished_at or now,
        kb_id=str(row.kb_id),
        purpose=UsagePurpose.SPACE_BACKFILL.value,
    )


async def backfill_cost(usage: UsageReader, row: SpaceMigrationTable, now: datetime) -> float:
    """一次迁移的回填花费（元）。"""
    summary = await usage.summary(cost_query(row, now))
    return summary.cost_cny


def _is_open(row: SpaceMigrationTable) -> bool:
    return row.status not in {status.value for status in MIGRATION_FINISHED_STATUSES}


async def open_migration_costs(
    usage: UsageReader, rows: Sequence[SpaceMigrationTable], now: datetime
) -> dict[uuid.UUID, float]:
    """列表用：只查未结束的那一条（同一个库至多一条），一次查询；已结束的花费在详情里查。

    用量门面只能按条件汇总、不能按迁移分组，逐条查又是循环里的 I/O，所以列表不给已结束迁移的花费。
    """
    current = next((row for row in rows if _is_open(row)), None)
    if current is None:
        return {}
    return {current.id: await backfill_cost(usage, current, now)}
