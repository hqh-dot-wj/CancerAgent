"""figure 阶段的轮次、批次、结果记录与汇总，都是纯函数（knowledge-figures-v1.md 第 5、8 节）。

figures.json 的结构见 state.py，阶段流程见 ingest/figure_stage.py。

- 开始一轮：blocks.json 变了（source 不同）、上一轮已收尾（finished）或 figures.json 读不懂时，
  开始新的一轮，started_at 重新计时。上一轮 described、decorative 且目标模型、提示词版本都相同的
  结果直接沿用，花费记 0（parse_report 里记的是这一轮的花费）；其余回到 pending、attempts 清零。
  否则续接上一轮，原样往下做。
- 文档顺序前 limit 张不同的图要描述，其余 skipped/over_limit。
- 每次任务最多处理 FIGURE_BATCH_SIZE 张 pending。可重试的错误 attempts 加 1，满
  MAX_FIGURE_ATTEMPTS 次记 failed，否则留在 pending 等下一次任务。
- 汇总按「处」计数：同一张图出现几处算几处，处数是 blocks.json 里指向它的 FIGURE 块数。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import islice
from typing import Any

from app.knowledge.ingest.figures.outcome import Described, Outcome, Rejected
from app.knowledge.ingest.figures.state import (
    DescriptionKind,
    FigureItem,
    FiguresFile,
    FigureStatus,
    SkipReason,
)
from app.knowledge.ingest.parsing import Block, BlockKind
from app.knowledge.ingest.parsing.figures import NOT_DESCRIBED_WARNING

__all__ = [
    "COST_DIGITS",
    "FAILED_WARNING",
    "FIGURE_BATCH_SIZE",
    "FIGURE_RETRY_BASE_SECONDS",
    "MAX_FIGURE_ATTEMPTS",
    "REJECTED_WARNING",
    "CallTarget",
    "apply_outcome",
    "figure_occurrences",
    "figure_report",
    "figure_warnings",
    "has_pending",
    "is_timed_out",
    "mark_finished",
    "next_batch",
    "retry_countdown",
    "settle_pending",
    "start_round",
    "with_item",
]

FIGURE_BATCH_SIZE = 32
MAX_FIGURE_ATTEMPTS = 3
# 本批有可重试的错误时，重新投递自己前先等一会儿：第 n 次失败后等 base × 2^(n-1) 秒
FIGURE_RETRY_BASE_SECONDS = 15
COST_DIGITS = 6
FAILED_WARNING = "figures_failed"
REJECTED_WARNING = "figures_rejected"
_UNKNOWN_CODE = "UNKNOWN"
# 这几条告警由 figure 阶段重新计算：已有的先去掉，收尾重跑时不会重复
_OWN_WARNINGS = (f"{NOT_DESCRIBED_WARNING}:", f"{FAILED_WARNING}:", f"{REJECTED_WARNING}:")

_PENDING = FigureItem(FigureStatus.PENDING)
_OVER_LIMIT = FigureItem(FigureStatus.SKIPPED, reason=SkipReason.OVER_LIMIT)
_RESULT_STATUSES = frozenset({FigureStatus.DESCRIBED, FigureStatus.DECORATIVE})


@dataclass(frozen=True, slots=True)
class CallTarget:
    """这一轮调用用的模型（知识库填的或配置默认的模型、路由别名）和提示词版本。"""

    target: str
    prompt_version: int


def figure_occurrences(blocks: Iterable[Block]) -> Counter[str]:
    """每张图出现的处数；键的顺序就是文档顺序（第一次出现的位置）。"""
    return Counter(
        block.figure for block in blocks if block.kind is BlockKind.FIGURE and block.figure
    )


# ---------------------------------------------------------------- 一轮的开始与续接


def _reusable(item: FigureItem, call: CallTarget) -> bool:
    return (
        item.status in _RESULT_STATUSES
        and item.target == call.target
        and item.prompt_version == call.prompt_version
    )


def _fresh(old: FigureItem | None, call: CallTarget) -> FigureItem:
    if old is not None and _reusable(old, call):
        return replace(old, tokens_in=0, tokens_out=0, cost_cny=0.0, attempts=0)
    return _PENDING


def _resumable(previous: FiguresFile, source: str, order: Sequence[str]) -> bool:
    if previous.finished or previous.source != source:
        return False
    return all(digest in previous.items for digest in order)


def start_round(
    previous: FiguresFile | None,
    *,
    source: str,
    now: float,
    order: Sequence[str],
    call: CallTarget,
    limit: int,
) -> FiguresFile:
    """order 是文档顺序里不同的图；previous 为 None 表示没有 figures.json 或读不懂。"""
    old: Mapping[str, FigureItem] = {}
    if previous is not None:
        if _resumable(previous, source, order):
            return previous
        old = previous.items
    items = {
        digest: _fresh(old.get(digest), call) if index < limit else _OVER_LIMIT
        for index, digest in enumerate(order)
    }
    return FiguresFile(source=source, started_at=now, items=items)


def next_batch(figures: FiguresFile, size: int = FIGURE_BATCH_SIZE) -> list[str]:
    """按文档顺序取前 size 张 pending 的图。"""
    pending = (d for d, item in figures.items.items() if item.status is FigureStatus.PENDING)
    return list(islice(pending, size))


def has_pending(figures: FiguresFile) -> bool:
    return any(item.status is FigureStatus.PENDING for item in figures.items.values())


def is_timed_out(figures: FiguresFile, now: float, timeout_seconds: float) -> bool:
    return now - figures.started_at >= timeout_seconds


def retry_countdown(attempts: int) -> float:
    return float(FIGURE_RETRY_BASE_SECONDS * 2 ** max(attempts - 1, 0))


# ---------------------------------------------------------------- 记录结果


def with_item(figures: FiguresFile, digest: str, item: FigureItem) -> FiguresFile:
    return replace(figures, items={**figures.items, digest: item})


def _described(spent: FigureItem, outcome: Described) -> FigureItem:
    decorative = outcome.kind is DescriptionKind.DECORATIVE
    return replace(
        spent,
        status=FigureStatus.DECORATIVE if decorative else FigureStatus.DESCRIBED,
        kind=outcome.kind,
        title=outcome.title,
        content="" if decorative else outcome.content,
        model=outcome.model,
        reason=None,
        error=None,
    )


def apply_outcome(item: FigureItem, outcome: Outcome, call: CallTarget) -> FigureItem:
    """一次调用的结果记到这张图上；attempts 加 1，花费在本轮里累加。"""
    attempts = item.attempts + 1
    if isinstance(outcome, Rejected):
        return replace(
            item,
            status=FigureStatus.SKIPPED,
            reason=SkipReason.REJECTED,
            error=outcome.code,
            attempts=attempts,
        )
    spent = replace(
        item,
        target=call.target,
        prompt_version=call.prompt_version,
        attempts=attempts,
        tokens_in=item.tokens_in + outcome.tokens_in,
        tokens_out=item.tokens_out + outcome.tokens_out,
        cost_cny=item.cost_cny + outcome.cost_cny,
    )
    if isinstance(outcome, Described):
        return _described(spent, outcome)
    if outcome.retryable and attempts < MAX_FIGURE_ATTEMPTS:
        return replace(spent, status=FigureStatus.PENDING, error=outcome.error)
    return replace(spent, status=FigureStatus.FAILED, error=outcome.error)


def settle_pending(
    figures: FiguresFile,
    status: FigureStatus,
    *,
    reason: SkipReason | None = None,
    error: str | None = None,
) -> FiguresFile:
    """剩下的 pending 一律记成 status（关了、被拒绝时 skipped，总时长用完时 timeout）。

    error 为 None 时保留上次可重试错误的错误码，方便查。
    """
    items = {
        digest: replace(
            item, status=status, reason=reason, error=error if error is not None else item.error
        )
        if item.status is FigureStatus.PENDING
        else item
        for digest, item in figures.items.items()
    }
    return replace(figures, items=items)


def mark_finished(figures: FiguresFile) -> FiguresFile:
    return replace(figures, finished=True)


# ---------------------------------------------------------------- 汇总：parse_report 与告警


def _status_counts(figures: FiguresFile, occurrences: Mapping[str, int]) -> Counter[FigureStatus]:
    counts: Counter[FigureStatus] = Counter()
    for digest, item in figures.items.items():
        counts[item.status] += occurrences.get(digest, 0)
    return counts


def _model_names(figures: FiguresFile) -> str | None:
    """出了结果的模型；用到了几个（如路由降级到备用模型）就按文档顺序用逗号连起来。"""
    names = dict.fromkeys(
        item.model
        for item in figures.items.values()
        if item.status in _RESULT_STATUSES and item.model
    )
    return ",".join(names) or None


def _rejected_codes(figures: FiguresFile) -> list[str]:
    codes = (
        item.error or _UNKNOWN_CODE
        for item in figures.items.values()
        if item.reason is SkipReason.REJECTED
    )
    return list(dict.fromkeys(codes))


def figure_warnings(
    counts: Mapping[FigureStatus, int], content: int, rejected: Sequence[str]
) -> list[str]:
    """content 是有内容的图的处数：没有变成文字的 = content − described − decorative。"""
    warnings: list[str] = []
    failed = counts.get(FigureStatus.FAILED, 0)
    if failed:
        warnings.append(f"{FAILED_WARNING}:{failed}")
    warnings += [f"{REJECTED_WARNING}:{code}" for code in rejected]
    done = counts.get(FigureStatus.DESCRIBED, 0) + counts.get(FigureStatus.DECORATIVE, 0)
    if content - done > 0:
        warnings.append(f"{NOT_DESCRIBED_WARNING}:{content - done}")
    return warnings


def _kept_warnings(existing: object) -> list[str]:
    if not isinstance(existing, list):
        return []
    return [str(code) for code in existing if not str(code).startswith(_OWN_WARNINGS)]


def _content_count(stats: Mapping[str, Any], occurrences: Mapping[str, int]) -> int:
    """解析阶段统计的有内容的处数；没有统计（如 F1 之前的报告）时按 FIGURE 块数算。"""
    content = stats.get("content")
    return content if isinstance(content, int) else sum(occurrences.values())


def figure_report(
    report: Mapping[str, Any], figures: FiguresFile, occurrences: Mapping[str, int]
) -> dict[str, Any]:
    """在原有的 parse_report.figures 上加识别结果与花费，重算图片理解的三条告警。"""
    base = report.get("figures")
    stats: dict[str, Any] = dict(base) if isinstance(base, Mapping) else {}
    counts = _status_counts(figures, occurrences)
    items = list(figures.items.values())
    stats |= {
        "described": counts[FigureStatus.DESCRIBED],
        "decorative": counts[FigureStatus.DECORATIVE],
        "failed": counts[FigureStatus.FAILED],
        "model": _model_names(figures),
        "tokens_in": sum(item.tokens_in for item in items),
        "tokens_out": sum(item.tokens_out for item in items),
        "cost_cny": round(sum(item.cost_cny for item in items), COST_DIGITS),
    }
    added = figure_warnings(counts, _content_count(stats, occurrences), _rejected_codes(figures))
    warnings = _kept_warnings(report.get("warnings")) + added
    return {**report, "figures": stats, "warnings": warnings}
