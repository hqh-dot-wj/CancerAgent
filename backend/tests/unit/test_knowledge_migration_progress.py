"""换模型的进度读数（knowledge-admin-v2.md 第 3.7 节）：速率、预计剩余、回填花费的查询条件。

纯函数加用量替身，不连数据库。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.knowledge.enums import MigrationStatus
from app.knowledge.schemas.spaces import MigrationOut
from app.knowledge.spaces.progress import (
    backfill_cost,
    backfill_pace,
    cost_query,
    open_migration_costs,
)
from app.knowledge.tables import SpaceMigrationTable
from app.model_hub.domain import UsagePurpose
from tests.helpers.knowledge_fakes import FakeUsage, usage_totals

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
KB_ID = uuid.uuid4()
COST = 0.42


def migration(
    status: MigrationStatus = MigrationStatus.BACKFILLING,
    *,
    done: int = 1200,
    total: int = 5000,
    started_minutes_ago: float | None = 4,
    finished_at: datetime | None = None,
) -> SpaceMigrationTable:
    started = None
    if started_minutes_ago is not None:
        started = NOW - timedelta(minutes=started_minutes_ago)
    return SpaceMigrationTable(
        id=uuid.uuid4(),
        kb_id=KB_ID,
        from_space_id=1,
        to_space_id=2,
        status=status.value,
        auto_switch=False,
        sweep_round=0,
        total_chunks=total,
        done_chunks=done,
        created_by="usr_owner",
        created_at=NOW - timedelta(minutes=10),
        updated_at=NOW,
        backfill_started_at=started,
        finished_at=finished_at,
    )


def test_rate_and_eta_while_backfilling() -> None:
    pace = backfill_pace(migration(), NOW)
    assert pace.rate_per_minute == pytest.approx(300.0)  # 1200 块 / 4 分钟
    assert pace.eta_seconds == 760  # (5000 - 1200) / 300 分钟 = 12.67 分钟


def test_no_pace_outside_backfill_or_before_it_starts() -> None:
    for status in (MigrationStatus.PREPARING, MigrationStatus.VERIFYING, MigrationStatus.READY):
        pace = backfill_pace(migration(status), NOW)
        assert (pace.rate_per_minute, pace.eta_seconds) == (None, None)
    assert backfill_pace(migration(started_minutes_ago=None), NOW).rate_per_minute is None
    # 刚进入回填的头一秒不给速率
    assert backfill_pace(migration(started_minutes_ago=0), NOW).rate_per_minute is None


def test_nothing_done_yet_has_zero_rate_and_no_eta() -> None:
    pace = backfill_pace(migration(done=0), NOW)
    assert (pace.rate_per_minute, pace.eta_seconds) == (0.0, None)


def test_done_beyond_estimate_means_nothing_left() -> None:
    pace = backfill_pace(migration(done=5200, total=5000), NOW)
    assert pace.eta_seconds == 0


def test_migration_out_carries_pace_and_cost() -> None:
    out = MigrationOut.from_row(migration(), now=NOW, cost_cny=COST)
    assert (out.rate_per_minute, out.eta_seconds, out.cost_cny) == (300.0, 760, COST)
    assert out.backfill_started_at == NOW - timedelta(minutes=4)


def test_cost_query_covers_the_whole_migration() -> None:
    running = cost_query(migration(), NOW)
    assert (running.since, running.until) == (NOW - timedelta(minutes=10), NOW)
    assert (running.kb_id, running.purpose) == (str(KB_ID), UsagePurpose.SPACE_BACKFILL.value)
    done_at = NOW - timedelta(minutes=1)
    finished = cost_query(migration(MigrationStatus.RETIRED, finished_at=done_at), NOW)
    assert finished.until == done_at


async def test_cost_comes_from_usage_summary() -> None:
    usage = FakeUsage(totals=usage_totals(cost_cny=COST, calls=3))
    assert await backfill_cost(usage, migration(), NOW) == COST
    [query] = usage.queries
    assert query.purpose == UsagePurpose.SPACE_BACKFILL.value


async def test_list_queries_only_the_open_migration_once() -> None:
    usage = FakeUsage(totals=usage_totals(cost_cny=COST))
    current = migration()
    older = migration(MigrationStatus.CANCELED, finished_at=NOW - timedelta(days=1))
    costs = await open_migration_costs(usage, [current, older], NOW)
    assert costs == {current.id: COST}
    assert len(usage.queries) == 1
    assert await open_migration_costs(usage, [older], NOW) == {}
    assert len(usage.queries) == 1
