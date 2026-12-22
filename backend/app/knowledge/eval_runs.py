"""评测作业的 worker 侧（docs/design/knowledge-v1.md 第 8.5 节「评测作业」）。

认领、执行、收尾、巡检。

做法同入库流水线（第 6.2 节）：认领租约 → 干活 → 凭租约提交 → 需要时投递下一步。

- 认领：一条带条件的 UPDATE … RETURNING（queued，或 running 且租约过期；并且 attempts < 3），
  认领后立即提交，评测期间不持有行锁。之后的写入都带 lease_token 条件，令牌对不上就什么都不写。
- 成功：同一个事务里先写知识库的 last_eval，再写作业行。加锁顺序和删库一致（先知识库行，再级联到
  作业行），两边不会互等。库已不在服务时记 failed、KNOWLEDGE_BASE_DELETING。
- 出错：没到 3 次放回 queued、30 秒后重投；到 3 次记 failed、EVAL_FAILED。单路检索失败是降级，
  记在 per_case.errors，不算出错。
- 巡检：queued 超过 2 分钟没动的补投；running 且租约过期的，次数没用完补投（认领条件会接住），
  用完记 failed。选中的行在同一条语句里刷新 updated_at：队列积压时 2 分钟内不会重复补投；
  SKIP LOCKED 让并发的巡检互不等待，也不碰正被认领的行。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from sqlalchemy import ColumnElement, ScalarSelect, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils import gather_bounded
from app.knowledge import task_names
from app.knowledge.enums import KnowledgeBaseStatus
from app.knowledge.retrieval import (
    EvalReport,
    RetrievalService,
    evaluate,
    knowledge_attribution,
    load_eval_cases,
)
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.schemas.eval import EvalRunStatus
from app.knowledge.tables import EvalRunTable, KnowledgeBaseTable
from app.model_hub.domain import UsagePurpose

__all__ = [
    "DISPATCH_CONCURRENCY",
    "EVAL_RUN_LEASE",
    "MAX_EVAL_ATTEMPTS",
    "RECONCILE_LIMIT",
    "RETRY_COUNTDOWN_SECONDS",
    "STALE_AFTER",
    "EvalLease",
    "EvalReconcileReport",
    "EvalRunErrorCode",
    "EvalRunOutcome",
    "EvalRunner",
    "claim_eval_run",
    "evaluate_with_retrieval",
    "execute_eval_run",
    "reconcile_eval_runs",
]

logger = logging.getLogger(__name__)

EVAL_RUN_LEASE = timedelta(minutes=30)
MAX_EVAL_ATTEMPTS = 3
RETRY_COUNTDOWN_SECONDS = 30.0
RECONCILE_LIMIT = 200
STALE_AFTER = timedelta(minutes=2)
DISPATCH_CONCURRENCY = 16  # 巡检补投时并发投递，broker 慢的时候一轮也不至于拖很久

_R = EvalRunTable
_KB = KnowledgeBaseTable
_QUEUED = EvalRunStatus.QUEUED.value
_RUNNING = EvalRunStatus.RUNNING.value


class EvalRunErrorCode(StrEnum):
    """写在作业行上的失败原因（第 13 节），只给接口和日志看。"""

    CASES_EMPTY = "EVAL_CASES_EMPTY"
    EVAL_FAILED = "EVAL_FAILED"
    KNOWLEDGE_BASE_DELETING = "KNOWLEDGE_BASE_DELETING"


class EvalRunOutcome(StrEnum):
    SKIPPED = "skipped"  # 没认领到：别人在做、已经结束，或次数用完
    LOST = "lost"  # 租约被别人拿走：这次的结果作废，什么都不写
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    RETRYING = "retrying"  # 出错，已放回 queued 等重投


@dataclass(frozen=True, slots=True)
class EvalLease:
    """一次认领。attempts 含这一次；options 是提交时存下的 JSON。"""

    run_id: uuid.UUID
    token: uuid.UUID
    kb_id: uuid.UUID
    attempts: int
    requested_by: str
    options: dict[str, Any] | None


class EvalRunner(Protocol):
    async def __call__(self, ctx: KnowledgeWorkerContext, lease: EvalLease) -> EvalReport:
        """跑这个作业的评测；抛出的异常一律按出错处理（计入次数、放回重试）。"""
        ...


# ---------------------------------------------------------------- 租约


def _claimable() -> ColumnElement[bool]:
    expired = and_(_R.status == _RUNNING, _R.lease_until < func.now())
    return and_(or_(_R.status == _QUEUED, expired), _R.attempts < MAX_EVAL_ATTEMPTS)


async def claim_eval_run(ctx: KnowledgeWorkerContext, run_id: uuid.UUID) -> EvalLease | None:
    """认领：置为 running、attempts + 1、换新令牌，第一次认领时记 started_at；认领后立即提交。"""
    token = uuid.uuid4()
    stmt = (
        update(_R)
        .where(_R.id == run_id, _claimable())
        .values(
            status=_RUNNING,
            attempts=_R.attempts + 1,
            lease_token=token,
            lease_until=func.now() + EVAL_RUN_LEASE,
            started_at=func.coalesce(_R.started_at, func.now()),
            updated_at=func.now(),
        )
        .returning(_R.kb_id, _R.attempts, _R.requested_by, _R.options)
        .execution_options(synchronize_session=False)
    )
    async with ctx.session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
        await session.commit()
    if row is None:
        return None
    return EvalLease(
        run_id=run_id,
        token=token,
        kb_id=row.kb_id,
        attempts=row.attempts,
        requested_by=row.requested_by,
        options=row.options,
    )


async def _release(session: AsyncSession, lease: EvalLease, values: Mapping[str, Any]) -> bool:
    """凭令牌放掉租约并写入 values；令牌对不上（租约被别人拿走）时影响 0 行，返回 False。"""
    stmt = (
        update(_R)
        .where(_R.id == lease.run_id, _R.lease_token == lease.token, _R.status == _RUNNING)
        .values({**values, "lease_token": None, "lease_until": None, "updated_at": func.now()})
        .returning(_R.id)
        .execution_options(synchronize_session=False)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def _settle(ctx: KnowledgeWorkerContext, lease: EvalLease, values: Mapping[str, Any]) -> bool:
    async with ctx.session_factory() as session:
        released = await _release(session, lease, values)
        await session.commit()
    return released


def _failed(code: EvalRunErrorCode) -> dict[str, Any]:
    return {
        "status": EvalRunStatus.FAILED.value,
        "error_code": code.value,
        "finished_at": func.now(),
    }


async def _send(
    ctx: KnowledgeWorkerContext, run_id: uuid.UUID, *, countdown: float | None = None
) -> bool:
    """提交之后调用。投递失败只记日志：作业行已经提交，巡检会补投。"""
    sent = await ctx.queue.send(task_names.RUN_EVAL_JOB, (str(run_id),), countdown=countdown)
    if not sent:
        logger.warning("评测作业投递失败，等巡检补投: %s", run_id)
    return sent


# ---------------------------------------------------------------- 执行


async def _kb_serving(ctx: KnowledgeWorkerContext, kb_id: uuid.UUID) -> bool:
    stmt = select(_KB.status).where(_KB.id == kb_id)
    async with ctx.session_factory() as session:
        status = (await session.execute(stmt)).scalar_one_or_none()
    return status == KnowledgeBaseStatus.ACTIVE.value


async def evaluate_with_retrieval(ctx: KnowledgeWorkerContext, lease: EvalLease) -> EvalReport:
    """默认评测器：在 worker 的会话上建检索服务，按提交时的参数跑这个库当前的全部用例。

    归因用 knowledge_attribution(提交人)：驻留上限同第 0 节，计量记在提交人名下、用途 eval_run。
    """
    options = None if lease.options is None else RetrievalOptions.model_validate(lease.options)
    async with ctx.session_factory() as session:
        cases = await load_eval_cases(session, lease.kb_id)
        service = RetrievalService(session, ctx.model_hub(session), ctx.settings)
        return await evaluate(
            service,
            kb_id=lease.kb_id,
            cases=cases,
            options=options,
            attribution=knowledge_attribution(
                lease.requested_by, kb_id=lease.kb_id, purpose=UsagePurpose.EVAL_RUN
            ),
        )


async def _fail(
    ctx: KnowledgeWorkerContext, lease: EvalLease, code: EvalRunErrorCode
) -> EvalRunOutcome:
    if not await _settle(ctx, lease, _failed(code)):
        return EvalRunOutcome.LOST
    logger.info("评测作业失败: run=%s code=%s", lease.run_id, code.value)
    return EvalRunOutcome.FAILED


async def _retry_or_fail(ctx: KnowledgeWorkerContext, lease: EvalLease) -> EvalRunOutcome:
    """没到 3 次放回 queued、过一会儿重投；到了 3 次记 failed、EVAL_FAILED。"""
    if lease.attempts >= MAX_EVAL_ATTEMPTS:
        return await _fail(ctx, lease, EvalRunErrorCode.EVAL_FAILED)
    if not await _settle(ctx, lease, {"status": _QUEUED}):
        return EvalRunOutcome.LOST
    await _send(ctx, lease.run_id, countdown=RETRY_COUNTDOWN_SECONDS)
    return EvalRunOutcome.RETRYING


async def _write_last_eval(
    session: AsyncSession, kb_id: uuid.UUID, payload: dict[str, Any]
) -> bool:
    """库还在服务时写 last_eval。

    不加 version（免得打断别人带 If-Match 的修改），也不动 updated_at。
    """
    stmt = (
        update(_KB)
        .where(_KB.id == kb_id, _KB.status == KnowledgeBaseStatus.ACTIVE.value)
        .values(last_eval=payload, updated_at=_KB.updated_at)
        .returning(_KB.id)
        .execution_options(synchronize_session=False)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def _succeed(
    ctx: KnowledgeWorkerContext, lease: EvalLease, report: EvalReport
) -> EvalRunOutcome:
    """作业行和 last_eval 写进同一份报告：评测报告加上运行时间和提交人，内容同以前的 last_eval。"""
    payload = report.dump() | {
        "ran_at": datetime.now(UTC).isoformat(),
        "ran_by": lease.requested_by,
    }
    succeeded = {
        "status": EvalRunStatus.SUCCEEDED.value,
        "report": payload,
        "error_code": None,
        "finished_at": func.now(),
    }
    async with ctx.session_factory() as session:
        written = await _write_last_eval(session, lease.kb_id, payload)
        values = succeeded if written else _failed(EvalRunErrorCode.KNOWLEDGE_BASE_DELETING)
        if not await _release(session, lease, values):
            await session.rollback()  # 租约丢了：刚写的 last_eval 一起作废
            return EvalRunOutcome.LOST
        await session.commit()
    if not written:
        return EvalRunOutcome.FAILED
    logger.info("评测作业完成: run=%s evaluated=%s", lease.run_id, report.evaluated_count)
    return EvalRunOutcome.SUCCEEDED


async def execute_eval_run(
    ctx: KnowledgeWorkerContext,
    run_id: uuid.UUID,
    *,
    evaluator: EvalRunner = evaluate_with_retrieval,
) -> EvalRunOutcome:
    """run_eval_job：认领 → 评测（不持有行锁）→ 凭租约写结果。认领不到就直接返回。"""
    lease = await claim_eval_run(ctx, run_id)
    if lease is None:
        return EvalRunOutcome.SKIPPED
    if not await _kb_serving(ctx, lease.kb_id):
        return await _fail(ctx, lease, EvalRunErrorCode.KNOWLEDGE_BASE_DELETING)
    try:
        report = await evaluator(ctx, lease)
    except Exception:
        # 检索模块的代码什么异常都可能有：一律计入次数，不让任务失败后无限补投
        logger.exception("评测作业出错: run=%s attempt=%s", run_id, lease.attempts)
        return await _retry_or_fail(ctx, lease)
    if report.evaluated_count == 0:
        # 用例全部失效（或提交后被删光）：重试也不会变好
        return await _fail(ctx, lease, EvalRunErrorCode.CASES_EMPTY)
    return await _succeed(ctx, lease, report)


# ---------------------------------------------------------------- 巡检


@dataclass(frozen=True, slots=True)
class EvalReconcileReport:
    redispatched: int
    failed: int


def _expired() -> ColumnElement[bool]:
    return and_(_R.status == _RUNNING, _R.lease_until < func.now())


def _picked(condition: ColumnElement[bool]) -> ScalarSelect[uuid.UUID]:
    """最久没动的先处理，每轮最多 RECONCILE_LIMIT 行；外层 UPDATE 会把条件再判断一遍。"""
    stmt = (
        select(_R.id)
        .where(condition)
        .order_by(_R.updated_at)
        .limit(RECONCILE_LIMIT)
        .with_for_update(skip_locked=True)
    )
    return stmt.scalar_subquery()


async def _redispatch(ctx: KnowledgeWorkerContext) -> int:
    """排队太久、或执行中崩溃（租约过期、次数没用完）的作业：刷新 updated_at 后补投。"""
    stale = _R.updated_at < func.now() - STALE_AFTER
    resumable = and_(_expired(), _R.attempts < MAX_EVAL_ATTEMPTS)
    due = and_(stale, or_(_R.status == _QUEUED, resumable))
    stmt = (
        update(_R)
        .where(_R.id.in_(_picked(due)), due)
        .values(updated_at=func.now())
        .returning(_R.id)
        .execution_options(synchronize_session=False)
    )
    async with ctx.session_factory() as session:
        run_ids = list((await session.execute(stmt)).scalars().all())
        await session.commit()

    async def _resend(run_id: uuid.UUID) -> bool:
        return await _send(ctx, run_id)

    await gather_bounded(run_ids, _resend, concurrency=DISPATCH_CONCURRENCY)
    return len(run_ids)


async def _give_up(ctx: KnowledgeWorkerContext) -> int:
    """租约过期、次数已经用完的作业（第 3 次执行中崩溃）：记 failed、EVAL_FAILED。"""
    exhausted = and_(_expired(), _R.attempts >= MAX_EVAL_ATTEMPTS)
    values = _failed(EvalRunErrorCode.EVAL_FAILED) | {
        "lease_token": None,
        "lease_until": None,
        "updated_at": func.now(),
    }
    stmt = (
        update(_R)
        .where(_R.id.in_(_picked(exhausted)), exhausted)
        .values(values)
        .returning(_R.id)
        .execution_options(synchronize_session=False)
    )
    async with ctx.session_factory() as session:
        run_ids = list((await session.execute(stmt)).scalars().all())
        await session.commit()
    if run_ids:
        logger.warning("评测作业次数用完，记为失败: %s", [str(run_id) for run_id in run_ids])
    return len(run_ids)


async def reconcile_eval_runs(ctx: KnowledgeWorkerContext) -> EvalReconcileReport:
    """reconcile_eval_runs：beat 每 60 秒调用一次。"""
    failed = await _give_up(ctx)
    redispatched = await _redispatch(ctx)
    return EvalReconcileReport(redispatched=redispatched, failed=failed)
