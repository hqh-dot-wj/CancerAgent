"""评测作业（第二轮 T3）的接线与纯函数：任务注册与路由、beat、任务壳、响应模型、表约束。"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import CheckConstraint
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import Settings
from app.core.database import Base
from app.core.worker_runtime import shutdown_worker_runtime
from app.knowledge import eval_runs, eval_tasks, task_names
from app.knowledge import tasks as knowledge_tasks
from app.knowledge.eval_runs import EvalReconcileReport, EvalRunOutcome
from app.knowledge.eval_service import _stored_options
from app.knowledge.runtime import KnowledgeWorkerContext, use_worker_context
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.schemas.eval import (
    ACTIVE_EVAL_RUN_STATUSES,
    EvalRunBriefOut,
    EvalRunOut,
    EvalRunStatus,
)
from app.knowledge.tables import EvalRunTable
from tests.helpers.knowledge_fakes import FakeModelHub, FakeObjectStorage, RecordingTaskQueue
from worker.beat_schedule import BEAT_SCHEDULE
from worker.celery_app import celery_app

pytestmark = pytest.mark.unit

EVAL_TASKS = (task_names.RUN_EVAL_JOB, task_names.RECONCILE_EVAL_RUNS)
REPORT: dict[str, Any] = {
    "space_id": 1,
    "case_count": 2,
    "evaluated_count": 1,
    "recall_at_5": 0.5,
    "mrr": 0.25,
    "vector_recall_at_5": 0.5,
    "stale_case_ids": [str(uuid.UUID(int=7))],
    "per_case": [
        {
            "case_id": str(uuid.UUID(int=8)),
            "recall_at_5": 0.5,
            "reciprocal_rank": 0.25,
            "vector_recall_at_5": 0.5,
            "first_hit_rank": 4,
            "retrieved_paragraph_ids": [],
            "errors": ["vector:1:EMBED_FAILED"],
        }
    ],
    "ran_at": "2026-12-21T08:00:00+00:00",
    "ran_by": "u_editor",
}


def options_of(**fields: Any) -> RetrievalOptions:
    return RetrievalOptions.model_validate(fields)


def run_row(status: EvalRunStatus, **fields: Any) -> EvalRunTable:
    now = datetime(2026, 12, 21, 8, tzinfo=UTC)
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "kb_id": uuid.uuid4(),
        "status": status.value,
        "requested_by": "u_editor",
        "attempts": 1,
        "created_at": now,
        "updated_at": now,
    }
    return EvalRunTable(**(values | fields))


# ---------------------------------------------------------------- 注册与调度


@pytest.mark.parametrize("name", EVAL_TASKS)
def test_tasks_registered_on_default_queue_without_autoretry(name: str) -> None:
    assert name in celery_app.tasks
    assert celery_app.amqp.router.route({}, name)["queue"].name == "default"
    # 重试由作业自己计数，不走 Celery 的自动重试
    assert not tuple(getattr(celery_app.tasks[name], "autoretry_for", ()))


def test_registered_through_knowledge_tasks_and_beat() -> None:
    assert eval_tasks in knowledge_tasks.REGISTERED_TASK_MODULES
    entry = BEAT_SCHEDULE["knowledge-reconcile-eval-runs"]
    assert entry["task"] == task_names.RECONCILE_EVAL_RUNS
    assert entry["schedule"].total_seconds() == 60
    assert entry["options"] == {"queue": "default"}


# ---------------------------------------------------------------- 任务壳


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[Any], Any]]:
    runs: list[Callable[[Any], Any]] = []

    def fake_run(fn: Callable[[Any], Any]) -> Any:
        runs.append(fn)
        if fn is eval_runs.reconcile_eval_runs:
            return EvalReconcileReport(redispatched=2, failed=1)
        return EvalRunOutcome.SUCCEEDED

    monkeypatch.setattr(eval_tasks, "run_knowledge_task", fake_run)
    return runs


def test_invalid_run_id_is_ignored(
    recorded: list[Callable[[Any], Any]], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert eval_tasks.run_eval_job("not-a-uuid") == eval_tasks.INVALID_ARGUMENT
    assert recorded == []
    assert "not-a-uuid" in caplog.text


def test_reconcile_returns_counts(recorded: list[Callable[[Any], Any]]) -> None:
    assert eval_tasks.reconcile_eval_runs() == {"redispatched": 2, "failed": 1}


@pytest.fixture
def worker_loop() -> Iterator[None]:
    """任务壳会建本进程的常驻事件循环：测试结束时关掉。"""
    try:
        yield
    finally:
        shutdown_worker_runtime()


def test_task_runs_in_the_given_worker_context(
    worker_loop: None, monkeypatch: pytest.MonkeyPatch, test_settings: Settings
) -> None:
    seen: list[tuple[KnowledgeWorkerContext, uuid.UUID]] = []

    async def fake_execute(ctx: KnowledgeWorkerContext, run_id: uuid.UUID) -> EvalRunOutcome:
        seen.append((ctx, run_id))
        return EvalRunOutcome.RETRYING

    monkeypatch.setattr(eval_runs, "execute_eval_run", fake_execute)
    hub = FakeModelHub()
    context = KnowledgeWorkerContext(
        settings=test_settings,
        session_factory=async_sessionmaker(),
        storage=FakeObjectStorage(),
        queue=RecordingTaskQueue(),
        model_hub_factory=lambda _session: hub,
    )
    run_id = uuid.uuid4()
    with use_worker_context(context):
        assert eval_tasks.run_eval_job(str(run_id)) == EvalRunOutcome.RETRYING.value
    assert seen == [(context, run_id)]


# ---------------------------------------------------------------- 响应模型与存储格式


def test_succeeded_run_carries_metrics_and_full_report() -> None:
    row = run_row(EvalRunStatus.SUCCEEDED, report=REPORT, options={"rerank": False})
    brief = EvalRunBriefOut.from_row(row)
    assert brief.metrics is not None
    assert (brief.metrics.recall_at_5, brief.metrics.mrr) == (0.5, 0.25)
    assert "report" not in brief.model_dump()
    full = EvalRunOut.from_row(row)
    assert full.report is not None
    assert (full.report.ran_by, len(full.report.per_case)) == ("u_editor", 1)
    assert full.options == options_of(rerank=False)
    assert full.id == str(row.id)


@pytest.mark.parametrize(
    "status", [EvalRunStatus.QUEUED, EvalRunStatus.RUNNING, EvalRunStatus.FAILED]
)
def test_unfinished_or_failed_runs_have_no_metrics(status: EvalRunStatus) -> None:
    row = run_row(status, error_code="EVAL_FAILED" if status is EvalRunStatus.FAILED else None)
    full = EvalRunOut.from_row(row)
    assert (full.metrics, full.report, full.options) == (None, None, None)
    assert full.status is status


def test_options_store_only_given_fields() -> None:
    assert _stored_options(None) is None
    assert _stored_options(options_of(rerank=False, top_n=3)) == {"rerank": False, "top_n": 3}
    restored = RetrievalOptions.model_validate(_stored_options(options_of(top_n=3)))
    assert restored == options_of(top_n=3)


def test_table_constraints_match_status_enum() -> None:
    table = Base.metadata.tables[EvalRunTable.__tablename__]
    [check] = [c for c in table.constraints if isinstance(c, CheckConstraint)]
    quoted = ", ".join(f"'{status.value}'" for status in EvalRunStatus)
    assert str(check.sqltext) == f"status IN ({quoted})"
    [active] = [index for index in table.indexes if index.unique]
    where = active.dialect_options["postgresql"]["where"]
    assert str(where) == f"status IN ({', '.join(repr(s.value) for s in ACTIVE_EVAL_RUN_STATUSES)})"
