"""本次构建各阶段的时间（knowledge-admin-v2.md 第 2.2 节）：纯计算，写库在 ingest/stages.py。

stage_timings 形如 ``{"parse": {"started_at": …, "finished_at": …, "ms": 1234, "runs": 1}}``，
时间存 ISO 8601 字符串。

- 开始时间是本次构建里第一次认领的时间；
- runs 是这一阶段被认领的次数：租约过期、可重试错误之后重新认领时加 1。
  处理完一批、重新投递自己（向量化分批、OCR 轮询、图片识别的等待）时 attempts 已归零，
  这种续跑不算重跑，runs 不变；
- 推进、收尾时记结束时间，耗时 = 结束 − 开始（含中间的排队和等待）。

重试、重新分块、重新解析、提交上传时，文档的 stage_timings 被清空（bases_service.restart_values）。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

__all__ = ["claimed_timings", "finished_timings"]

MS_PER_SECOND = 1000


def _entries(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    return dict(raw) if isinstance(raw, Mapping) else {}


def _runs(entry: Mapping[str, Any]) -> int:
    value = entry.get("runs")
    return value if isinstance(value, int) and value >= 0 else 0


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def claimed_timings(
    raw: Mapping[str, Any] | None, stage: str, *, attempts: int, now: datetime
) -> dict[str, Any] | None:
    """认领成功之后的 stage_timings；返回 None 表示不用改（续跑）。attempts 是认领后的次数。"""
    timings = _entries(raw)
    entry = timings.get(stage)
    if isinstance(entry, Mapping) and attempts <= 1:
        return None
    current = dict(entry) if isinstance(entry, Mapping) else {"started_at": now.isoformat()}
    current["runs"] = _runs(current) + 1
    timings[stage] = current
    return timings


def finished_timings(raw: Mapping[str, Any] | None, stage: str, *, now: datetime) -> dict[str, Any]:
    """阶段提交（推进或收尾）之后的 stage_timings：记结束时间和耗时。"""
    timings = _entries(raw)
    entry = timings.get(stage)
    current = dict(entry) if isinstance(entry, Mapping) else {"runs": 1}
    started = _parse_time(current.get("started_at"))
    current["finished_at"] = now.isoformat()
    if started is not None:
        current["ms"] = max(0, round((now - started).total_seconds() * MS_PER_SECOND))
    timings[stage] = current
    return timings
