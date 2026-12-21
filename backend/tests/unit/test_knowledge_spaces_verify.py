"""换模型校验的评判（spaces/verify.judge，纯函数）与任务壳的参数校验。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

import pytest

from app.knowledge.spaces import tasks
from app.knowledge.spaces.state import EVAL_METRICS_KEY
from app.knowledge.spaces.verify import EVAL_MAX_DROP, EvalComparison, judge

pytestmark = pytest.mark.unit


@dataclass(frozen=True)
class Report:
    space_id: int
    recall_at_5: float
    mrr: float
    vector_recall_at_5: float = 0.5
    case_count: int = 10
    evaluated_count: int = 10

    def dump(self) -> dict[str, Any]:
        return {**asdict(self), "cases": []}


def compare(old: Report, new: Report) -> EvalComparison:
    return EvalComparison(old=old, new=new)


def test_no_eval_set_is_not_evaluated() -> None:
    verdict = judge(None)
    assert verdict.passed is None
    assert verdict.report is None


@pytest.mark.parametrize(
    ("new_recall", "new_mrr", "passed"),
    [
        (0.80, 0.70, True),  # 持平
        (0.90, 0.75, True),  # 变好
        (0.78, 0.68, True),  # 两项都恰好下降 0.02：不被浮点误差判成不达标
        (0.779, 0.70, False),  # Recall@5 下降超过 0.02
        (0.80, 0.679, False),  # MRR 下降超过 0.02
        (0.70, 0.60, False),
    ],
)
def test_drop_threshold(new_recall: float, new_mrr: float, passed: bool) -> None:
    old = Report(space_id=1, recall_at_5=0.80, mrr=0.70)
    new = Report(space_id=2, recall_at_5=new_recall, mrr=new_mrr)
    assert judge(compare(old, new)).passed is passed


def test_report_keeps_summary_and_full_reports() -> None:
    old = Report(space_id=1, recall_at_5=0.8, mrr=0.7, vector_recall_at_5=0.6)
    new = Report(space_id=2, recall_at_5=0.7, mrr=0.6, vector_recall_at_5=0.65)
    report = judge(compare(old, new)).report
    assert report is not None
    metrics = report[EVAL_METRICS_KEY]
    assert metrics["max_drop"] == EVAL_MAX_DROP
    assert metrics["old"] == {
        "space_id": 1,
        "case_count": 10,
        "evaluated_count": 10,
        "recall_at_5": 0.8,
        "mrr": 0.7,
        "vector_recall_at_5": 0.6,
    }
    assert metrics["new"]["vector_recall_at_5"] == 0.65
    assert report["old"] == old.dump()
    assert report["new"] == new.dump()


@pytest.mark.parametrize(("old_count", "new_count"), [(0, 10), (10, 0), (0, 0)])
def test_all_cases_stale_is_not_evaluated(old_count: int, new_count: int) -> None:
    """用例全部失效时指标都记 0：按未评测处理，不算不达标，也不允许自动切换。"""
    old = Report(space_id=1, recall_at_5=0.0, mrr=0.0, evaluated_count=old_count)
    new = Report(space_id=2, recall_at_5=0.0, mrr=0.0, evaluated_count=new_count)
    verdict = judge(compare(old, new))
    assert verdict.passed is None
    assert verdict.report is not None


@pytest.mark.parametrize("raw", ["", "not-a-uuid", "123"])
def test_task_shells_drop_invalid_ids(raw: str) -> None:
    """参数不是 id 时直接放弃，不进 worker 上下文（这里没有上下文，进了就会报错）。"""
    assert tasks.embed_backfill_batch(raw) == tasks.INVALID_ARGUMENT
    assert tasks.verify_space_migration(raw) == tasks.INVALID_ARGUMENT
    assert tasks.purge_space_vectors(raw, 2) == 0
