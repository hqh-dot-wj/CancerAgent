"""换模型状态机（spaces/state.py）：每个合法转移、每个不合法转移，以及补投、退役空间、回填去向。"""

from __future__ import annotations

import itertools
import uuid

import pytest

from app.core.errors import AppError
from app.knowledge import task_names
from app.knowledge.enums import MIGRATION_FINISHED_STATUSES, MigrationStatus
from app.knowledge.spaces.state import (
    BACKFILL_STATUSES,
    OPEN_STATUSES,
    RETIRABLE_STATUSES,
    TRANSITIONS,
    BackfillStep,
    FollowUp,
    MigrationEvent,
    allowed,
    backfill_followup,
    backfill_step,
    next_status,
    purge_followup,
    redispatch_task,
    retired_space,
    verify_followup,
)

pytestmark = pytest.mark.unit

S = MigrationStatus
E = MigrationEvent

# 设计文档第 9.1 节的状态图，逐条写出来：和 TRANSITIONS 互相核对
EXPECTED: dict[tuple[MigrationStatus, MigrationEvent], MigrationStatus] = {
    (S.PREPARING, E.BACKFILL): S.BACKFILLING,
    (S.BACKFILLING, E.BACKFILL): S.BACKFILLING,
    (S.BACKFILLING, E.VERIFY): S.VERIFYING,
    (S.BACKFILLING, E.FAIL): S.FAILED,
    (S.VERIFYING, E.INCOMPLETE): S.BACKFILLING,
    (S.VERIFYING, E.VERIFIED): S.READY,
    (S.VERIFYING, E.FAIL): S.FAILED,  # 评测尝试用完（第 9.1 节的图之外，主控要求的上限）
    (S.READY, E.INCOMPLETE): S.BACKFILLING,
    (S.READY, E.SWITCH): S.SWITCHED,
    (S.SWITCHED, E.ROLLBACK): S.ROLLED_BACK,
    (S.SWITCHED, E.RETIRE): S.RETIRED,
    (S.ROLLED_BACK, E.RETIRE): S.RETIRED,
    (S.FAILED, E.RETRY): S.BACKFILLING,
    (S.PREPARING, E.CANCEL): S.CANCELED,
    (S.BACKFILLING, E.CANCEL): S.CANCELED,
    (S.VERIFYING, E.CANCEL): S.CANCELED,
    (S.READY, E.CANCEL): S.CANCELED,
    (S.FAILED, E.CANCEL): S.CANCELED,
}

ALL_PAIRS = list(itertools.product(MigrationStatus, MigrationEvent))
ILLEGAL = [pair for pair in ALL_PAIRS if pair not in EXPECTED]


def test_transition_table_matches_design() -> None:
    assert dict(TRANSITIONS) == EXPECTED


@pytest.mark.parametrize(("status", "event"), list(EXPECTED), ids=lambda item: str(item))
def test_legal_transition(status: MigrationStatus, event: MigrationEvent) -> None:
    assert allowed(status, event)
    assert allowed(status.value, event)  # 库里读出的是字符串
    assert next_status(status, event) is EXPECTED[(status, event)]
    assert next_status(status.value, event) is EXPECTED[(status, event)]


@pytest.mark.parametrize(("status", "event"), ILLEGAL, ids=lambda item: str(item))
def test_illegal_transition_is_409(status: MigrationStatus, event: MigrationEvent) -> None:
    assert not allowed(status, event)
    with pytest.raises(AppError) as caught:
        next_status(status.value, event)
    assert caught.value.status_code == 409
    assert caught.value.code == "SPACE_MIGRATION_STATE"
    assert status.value in str(caught.value.detail)


def test_every_pair_is_covered() -> None:
    assert len(EXPECTED) + len(ILLEGAL) == len(MigrationStatus) * len(MigrationEvent)


@pytest.mark.parametrize("event", list(MigrationEvent))
def test_unknown_status_allows_nothing(event: MigrationEvent) -> None:
    assert not allowed("archived", event)
    with pytest.raises(AppError):
        next_status("archived", event)


def test_finished_statuses_are_terminal() -> None:
    for status, event in itertools.product(MIGRATION_FINISHED_STATUSES, MigrationEvent):
        assert not allowed(status, event)


def test_status_groups() -> None:
    assert frozenset(MigrationStatus) == OPEN_STATUSES | MIGRATION_FINISHED_STATUSES
    assert not OPEN_STATUSES & MIGRATION_FINISHED_STATUSES
    assert set(BACKFILL_STATUSES) == {S.PREPARING, S.BACKFILLING}
    assert set(RETIRABLE_STATUSES) == {status for status, event in EXPECTED if event is E.RETIRE}


@pytest.mark.parametrize(
    ("status", "task"),
    [
        (S.PREPARING, task_names.EMBED_BACKFILL_BATCH),
        (S.BACKFILLING, task_names.EMBED_BACKFILL_BATCH),
        (S.VERIFYING, task_names.VERIFY_SPACE_MIGRATION),
        (S.READY, None),
        (S.SWITCHED, None),
        (S.ROLLED_BACK, None),
        (S.FAILED, None),
        (S.RETIRED, None),
        (S.CANCELED, None),
    ],
)
def test_redispatch_task(status: MigrationStatus, task: str | None) -> None:
    assert redispatch_task(status) == task
    assert redispatch_task(status.value) == task


def test_redispatch_unknown_status() -> None:
    assert redispatch_task("archived") is None


def test_retired_space() -> None:
    assert retired_space(S.SWITCHED, from_space_id=1, to_space_id=2) == 1
    assert retired_space("rolled_back", from_space_id=1, to_space_id=2) == 2


@pytest.mark.parametrize("status", [s for s in MigrationStatus if s not in RETIRABLE_STATUSES])
def test_retired_space_outside_retention(status: MigrationStatus) -> None:
    with pytest.raises(AppError) as caught:
        retired_space(status, from_space_id=1, to_space_id=2)
    assert caught.value.code == "SPACE_MIGRATION_STATE"


PAGE = 512


@pytest.mark.parametrize(
    ("fetched", "round_started", "written", "step"),
    [
        (PAGE, True, PAGE, BackfillStep.CONTINUE),  # 取满一页：本轮还没扫完
        (PAGE, False, 0, BackfillStep.CONTINUE),
        (0, True, 0, BackfillStep.VERIFY),  # 从头扫，一条都不缺
        (3, True, 0, BackfillStep.VERIFY),  # 取到了但都没写（内容已变），交给校验判断
        (3, True, 3, BackfillStep.SWEEP),  # 本轮只有一页，写过：再补扫一轮
        (0, False, 0, BackfillStep.SWEEP),  # 跨页的轮次按写过算，不提前进校验
        (10, False, 10, BackfillStep.SWEEP),
    ],
)
def test_backfill_step(fetched: int, round_started: bool, written: int, step: BackfillStep) -> None:
    result = backfill_step(
        fetched=fetched, page_size=PAGE, round_started=round_started, written=written
    )
    assert result is step


def test_followups() -> None:
    migration_id, kb_id = uuid.uuid4(), uuid.uuid4()
    assert backfill_followup(migration_id) == FollowUp(
        task_names.EMBED_BACKFILL_BATCH, (str(migration_id),)
    )
    assert backfill_followup(migration_id, countdown=5.0).countdown == 5.0
    assert verify_followup(migration_id) == FollowUp(
        task_names.VERIFY_SPACE_MIGRATION, (str(migration_id),)
    )
    assert purge_followup(kb_id, 7) == FollowUp(task_names.PURGE_SPACE_VECTORS, (str(kb_id), 7))
