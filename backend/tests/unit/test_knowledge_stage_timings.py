"""阶段时间的计算（knowledge-admin-v2.md 第 2.2 节）与下载用的 Content-Disposition。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import pytest

from app.core.storage import attachment_disposition
from app.knowledge.ingest.stage_timings import claimed_timings, finished_timings

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)


def test_first_claim_records_start_and_one_run() -> None:
    timings = claimed_timings({}, "parse", attempts=1, now=T0)
    assert timings == {"parse": {"started_at": T0.isoformat(), "runs": 1}}


def test_continuation_does_not_count_as_rerun() -> None:
    """向量化分批、OCR 轮询续跑时 attempts 已归零，再认领是 1：不改。"""
    started = claimed_timings({}, "embed", attempts=1, now=T0)
    assert claimed_timings(started, "embed", attempts=1, now=T0 + timedelta(seconds=5)) is None


def test_rerun_after_lease_expiry_adds_a_run_and_keeps_start() -> None:
    started = claimed_timings({"parse": {"ms": 3}}, "chunk", attempts=1, now=T0)
    assert started is not None
    rerun = claimed_timings(started, "chunk", attempts=2, now=T0 + timedelta(minutes=5))
    assert rerun == {"parse": {"ms": 3}, "chunk": {"started_at": T0.isoformat(), "runs": 2}}


def test_finish_records_end_and_duration() -> None:
    started = claimed_timings({}, "parse", attempts=1, now=T0)
    done = finished_timings(started, "parse", now=T0 + timedelta(seconds=1.5))
    assert done["parse"] == {
        "started_at": T0.isoformat(),
        "runs": 1,
        "finished_at": (T0 + timedelta(seconds=1.5)).isoformat(),
        "ms": 1500,
    }


def test_finish_without_start_or_with_broken_entries_still_works() -> None:
    done = finished_timings({"parse": "坏数据"}, "parse", now=T0)
    assert done["parse"] == {"runs": 1, "finished_at": T0.isoformat()}
    assert claimed_timings(None, "ocr", attempts=3, now=T0) == {
        "ocr": {"started_at": T0.isoformat(), "runs": 1}
    }
    broken = {"ocr": {"started_at": "不是时间", "runs": "x"}}
    assert claimed_timings(broken, "ocr", attempts=2, now=T0) == {
        "ocr": {"started_at": "不是时间", "runs": 1}
    }
    assert "ms" not in finished_timings(broken, "ocr", now=T0)["ocr"]


def test_attachment_disposition_keeps_original_name() -> None:
    name = '产品 手册"v2".pdf'
    assert attachment_disposition(name) == (
        f"attachment; filename=\"__ ___v2_.pdf\"; filename*=UTF-8''{quote(name, safe='')}"
    )
    assert attachment_disposition("../etc/passwd") == (
        "attachment; filename=\"passwd\"; filename*=UTF-8''passwd"
    )
