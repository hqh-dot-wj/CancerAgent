"""换模型的校验 verify_space_migration（docs/design/knowledge-v1.md 第 9.2 节），在 worker 里执行。

1. 完整性：全库在服务的分块（transitions.serving_chunks）在目标空间里都要有 content_sha 一致的
   向量；有缺失就回到回填。
2. 评测：有评测集就对新旧两个空间各跑一次 evaluate，参数相同。Recall@5 和 MRR 的下降都不超过
   0.02 时 eval_passed=true；没有评测集、或用例全部失效时为 null。
3. 结果写进 eval_report，状态变为 ready。auto_switch 为真且评测达标时，在同一个事务里接着切换：
   不会出现「已 ready 但进程崩了、自动切换没做」的中间态。
4. 重跑有上限：每次认领都计一次尝试（评测器抛异常、进程中途崩掉都算），一轮校验最多评测
   VERIFY_MAX_ATTEMPTS 次，用完置为 failed、error_code=EVAL_FAILED，可以 retry。计数放在
   eval_report 的 attempts 里：进入校验时 eval_report 被清空，评测完成时被正式报告覆盖，不加新列。

评测器是可注入的协议：默认实现调检索模块的 evaluate，测试里换成假的。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge.enums import MigrationStatus
from app.knowledge.retrieval import (
    RetrievalService,
    evaluate,
    knowledge_attribution,
    load_eval_cases,
)
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.spaces.backfill import (
    ERROR_DETAIL_MAX_LENGTH,
    SWEEP_COUNTDOWN_SECONDS,
    Lease,
    claim,
    describe_error,
    release_lease,
)
from app.knowledge.spaces.state import (
    EVAL_METRICS_KEY,
    MigrationEvent,
    backfill_followup,
    next_status,
    verify_followup,
)
from app.knowledge.spaces.transitions import (
    apply_switch,
    has_vector,
    lock_base,
    release,
    send_followups,
    serving_chunks,
)
from app.knowledge.tables import ChunkTable, SpaceMigrationTable
from app.model_hub.domain import UsagePurpose

__all__ = [
    "ATTEMPTS_KEY",
    "EVAL_FAILED_CODE",
    "EVAL_MAX_DROP",
    "VERIFY_MAX_ATTEMPTS",
    "VERIFY_RETRY_SECONDS",
    "EvalComparison",
    "EvalTarget",
    "EvalVerdict",
    "MigrationEvaluator",
    "SpaceEvalReport",
    "VerifyOutcome",
    "count_missing",
    "evaluate_with_retrieval",
    "judge",
    "run_verify",
]

logger = logging.getLogger(__name__)

EVAL_MAX_DROP = 0.02
# 下降量先按这个精度取整再比：恰好下降 0.02 算达标，不被浮点误差判成不达标
_DROP_DIGITS = 6
EVAL_FAILED_CODE = "EVAL_FAILED"
VERIFY_MAX_ATTEMPTS = 3
# 评测失败后隔多久重试：第 n 次失败后等 n 倍
VERIFY_RETRY_SECONDS = 60.0
ATTEMPTS_KEY = "attempts"
LAST_ERROR_KEY = "last_error"

_M = SpaceMigrationTable
_VERIFYING = MigrationStatus.VERIFYING


class SpaceEvalReport(Protocol):
    """评测报告里换模型要用的字段；检索模块的 EvalReport 满足它。"""

    @property
    def space_id(self) -> int: ...
    @property
    def case_count(self) -> int: ...
    @property
    def evaluated_count(self) -> int: ...
    @property
    def recall_at_5(self) -> float: ...
    @property
    def mrr(self) -> float: ...
    @property
    def vector_recall_at_5(self) -> float: ...

    def dump(self) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class EvalTarget:
    kb_id: uuid.UUID
    old_space_id: int
    new_space_id: int
    requested_by: str | None = None  # 换模型的发起人：评测的计量记在他名下


@dataclass(frozen=True, slots=True)
class EvalComparison:
    old: SpaceEvalReport
    new: SpaceEvalReport


class MigrationEvaluator(Protocol):
    async def __call__(
        self, ctx: KnowledgeWorkerContext, target: EvalTarget
    ) -> EvalComparison | None:
        """同一批用例、相同参数，新旧空间各评一次；这个库没有评测用例时返回 None。"""
        ...


async def evaluate_with_retrieval(
    ctx: KnowledgeWorkerContext, target: EvalTarget
) -> EvalComparison | None:
    """默认评测器：检索模块的 evaluate，用 space_id 指定空间，不改知识库的服务空间。"""
    async with ctx.session_factory() as session:
        cases = await load_eval_cases(session, target.kb_id)
        if not cases:
            return None
        service = RetrievalService(session, ctx.model_hub(session), ctx.settings)
        attribution = knowledge_attribution(
            target.requested_by, kb_id=target.kb_id, purpose=UsagePurpose.EVAL_RUN
        )
        old = await evaluate(
            service,
            kb_id=target.kb_id,
            cases=cases,
            space_id=target.old_space_id,
            attribution=attribution,
        )
        new = await evaluate(
            service,
            kb_id=target.kb_id,
            cases=cases,
            space_id=target.new_space_id,
            attribution=attribution,
        )
    return EvalComparison(old=old, new=new)


# ---------------------------------------------------------------- 评判（纯函数）


@dataclass(frozen=True, slots=True)
class EvalVerdict:
    passed: bool | None
    report: dict[str, Any] | None


def _metrics(report: SpaceEvalReport) -> dict[str, Any]:
    return {
        "space_id": report.space_id,
        "case_count": report.case_count,
        "evaluated_count": report.evaluated_count,
        "recall_at_5": report.recall_at_5,
        "mrr": report.mrr,
        "vector_recall_at_5": report.vector_recall_at_5,
    }


def _within_drop(old: float, new: float) -> bool:
    return round(old - new, _DROP_DIGITS) <= EVAL_MAX_DROP


def judge(comparison: EvalComparison | None) -> EvalVerdict:
    """Recall@5、MRR 的下降都不超过 0.02 才算达标；没有可评测的用例时为 None（未评测）。

    报告里 metrics 是两边指标的摘要（强制切换的审计摘要取它），old、new 是完整报告。
    """
    if comparison is None:
        return EvalVerdict(passed=None, report=None)
    old, new = comparison.old, comparison.new
    report = {
        EVAL_METRICS_KEY: {"max_drop": EVAL_MAX_DROP, "old": _metrics(old), "new": _metrics(new)},
        "old": old.dump(),
        "new": new.dump(),
    }
    if not old.evaluated_count or not new.evaluated_count:
        return EvalVerdict(passed=None, report=report)
    passed = _within_drop(old.recall_at_5, new.recall_at_5) and _within_drop(old.mrr, new.mrr)
    return EvalVerdict(passed=passed, report=report)


# ---------------------------------------------------------------- 校验任务


class VerifyOutcome(StrEnum):
    SKIPPED = "skipped"  # 没认领到：别人在做，或状态已经变了
    LOST = "lost"  # 租约被拿走或迁移被取消：结果作废
    INCOMPLETE = "incomplete"  # 新空间缺向量：回到回填
    RETRYING = "retrying"  # 评测出错：稍后重投校验
    FAILED = "failed"  # 评测尝试用完
    READY = "ready"
    SWITCHED = "switched"


async def count_missing(session: AsyncSession, kb_id: uuid.UUID, space_id: int) -> tuple[int, int]:
    """在服务的分块数，以及其中在这个空间里缺 content_sha 一致向量的分块数。"""
    counts = select(func.count(), func.count().filter(~has_vector(space_id)))
    stmt = serving_chunks(counts.select_from(ChunkTable), kb_id)
    total, missing = (await session.execute(stmt)).one()
    return int(total), int(missing)


async def _back_to_backfill(
    ctx: KnowledgeWorkerContext, lease: Lease, *, total: int, missing: int
) -> VerifyOutcome:
    values = {
        "status": next_status(_VERIFYING, MigrationEvent.INCOMPLETE).value,
        "cursor_chunk_id": None,
        "sweep_round": _M.sweep_round + 1,
        "total_chunks": total,
        "done_chunks": total - missing,
    }
    if not await release_lease(ctx, lease, values, status=_VERIFYING):
        return VerifyOutcome.LOST
    logger.info("换模型校验发现缺向量 %s 条，回到回填: migration=%s", missing, lease.migration_id)
    followup = backfill_followup(lease.migration_id, countdown=SWEEP_COUNTDOWN_SECONDS)
    await send_followups(ctx.queue, [followup])
    return VerifyOutcome.INCOMPLETE


async def _lock_leased(session: AsyncSession, lease: Lease) -> SpaceMigrationTable | None:
    """先锁知识库行再锁迁移行（自动切换要改知识库）；令牌或状态对不上返回 None。"""
    if await lock_base(session, lease.kb_id) is None:
        return None
    stmt = (
        select(_M)
        .where(
            _M.id == lease.migration_id,
            _M.lease_token == lease.token,
            _M.status == _VERIFYING.value,
        )
        .with_for_update()
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _auto_switch(
    ctx: KnowledgeWorkerContext, session: AsyncSession, migration: SpaceMigrationTable
) -> VerifyOutcome:
    """没有评测集时不自动切：eval_passed 为 null 不算达标。"""
    if not (migration.auto_switch and migration.eval_passed is True):
        return VerifyOutcome.READY
    retention = ctx.settings.knowledge_space_retention_days
    switched = await apply_switch(session, migration, switched_by=None, retention_days=retention)
    return VerifyOutcome.SWITCHED if switched else VerifyOutcome.INCOMPLETE


async def _settle(
    ctx: KnowledgeWorkerContext, lease: Lease, *, total: int, verdict: EvalVerdict
) -> VerifyOutcome:
    async with ctx.session_factory() as session:
        migration = await _lock_leased(session, lease)
        if migration is None:
            await session.rollback()
            return VerifyOutcome.LOST
        migration.status = next_status(migration.status, MigrationEvent.VERIFIED).value
        migration.total_chunks = total
        migration.done_chunks = total
        migration.eval_report = verdict.report
        migration.eval_passed = verdict.passed
        release(migration)
        outcome = await _auto_switch(ctx, session, migration)
        await session.commit()
    logger.info("换模型校验完成: migration=%s outcome=%s", lease.migration_id, outcome.value)
    if outcome is VerifyOutcome.INCOMPLETE:
        followup = backfill_followup(lease.migration_id, countdown=SWEEP_COUNTDOWN_SECONDS)
        await send_followups(ctx.queue, [followup])
    return outcome


async def _begin_attempt(ctx: KnowledgeWorkerContext, lease: Lease) -> int | None:
    """认领之后先记一次尝试，返回这是第几次；租约丢了返回 None。

    认领时就计数：评测途中进程崩掉、靠巡检补投的那几次也算进去，重跑次数才真有上限。
    """
    attempts = func.coalesce(_M.eval_report[ATTEMPTS_KEY].as_integer(), 0) + 1
    stmt = (
        update(_M)
        .where(
            _M.id == lease.migration_id,
            _M.lease_token == lease.token,
            _M.status == _VERIFYING.value,
        )
        .values(eval_report=func.jsonb_build_object(ATTEMPTS_KEY, attempts))
        .returning(_M.eval_report)
        .execution_options(synchronize_session=False)
    )
    async with ctx.session_factory() as session:
        report = (await session.execute(stmt)).scalar_one_or_none()
        await session.commit()
    return None if report is None else int(report[ATTEMPTS_KEY])


async def _give_up(ctx: KnowledgeWorkerContext, lease: Lease, detail: str) -> VerifyOutcome:
    values = {
        "status": next_status(_VERIFYING, MigrationEvent.FAIL).value,
        "error_code": EVAL_FAILED_CODE,
        "error_detail": detail[:ERROR_DETAIL_MAX_LENGTH],
    }
    if not await release_lease(ctx, lease, values, status=_VERIFYING):
        return VerifyOutcome.LOST
    logger.warning("换模型校验放弃: migration=%s %s", lease.migration_id, detail)
    return VerifyOutcome.FAILED


async def _evaluation_failed(
    ctx: KnowledgeWorkerContext, lease: Lease, attempt: int, exc: Exception
) -> VerifyOutcome:
    """尝试没用完时放掉租约、过一会儿重投；用完了就置为 failed。"""
    detail = describe_error(exc)
    if attempt >= VERIFY_MAX_ATTEMPTS:
        return await _give_up(ctx, lease, f"评测连续 {attempt} 次失败：{detail}")
    values = {"eval_report": {ATTEMPTS_KEY: attempt, LAST_ERROR_KEY: detail}}
    if not await release_lease(ctx, lease, values, status=_VERIFYING):
        return VerifyOutcome.LOST
    followup = verify_followup(lease.migration_id, countdown=VERIFY_RETRY_SECONDS * attempt)
    await send_followups(ctx.queue, [followup])
    return VerifyOutcome.RETRYING


async def run_verify(
    ctx: KnowledgeWorkerContext,
    migration_id: uuid.UUID,
    *,
    evaluator: MigrationEvaluator = evaluate_with_retrieval,
) -> VerifyOutcome:
    """verify_space_migration：凭租约校验；评测期间不持有任何行锁，最后一个事务里写结果。"""
    lease = await claim(ctx, migration_id, statuses=(_VERIFYING,), status=_VERIFYING)
    attempt = await _begin_attempt(ctx, lease) if lease is not None else None
    if lease is None or attempt is None:
        return VerifyOutcome.SKIPPED if lease is None else VerifyOutcome.LOST
    if attempt > VERIFY_MAX_ATTEMPTS:
        return await _give_up(ctx, lease, f"评测试了 {VERIFY_MAX_ATTEMPTS} 次都没有完成")
    async with ctx.session_factory() as session:
        total, missing = await count_missing(session, lease.kb_id, lease.to_space_id)
    if missing:
        return await _back_to_backfill(ctx, lease, total=total, missing=missing)
    target = EvalTarget(lease.kb_id, lease.from_space_id, lease.to_space_id, lease.created_by)
    try:
        comparison = await evaluator(ctx, target)
    except Exception as exc:
        # 评测器是检索模块的代码，什么异常都可能有：一律计入尝试，不让任务失败后无限补投
        logger.exception("换模型评测失败: migration=%s attempt=%s", migration_id, attempt)
        return await _evaluation_failed(ctx, lease, attempt, exc)
    return await _settle(ctx, lease, total=total, verdict=judge(comparison))
