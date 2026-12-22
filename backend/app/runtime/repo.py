"""runtime 模块的数据访问（docs/design/agent-v1.md 第 8、11.3–11.5、14.9 节），只在本模块内部用。

- 这里只有接口、巡检、停机和清理要的读写；引擎自己的状态转换和步骤写入在 engine/ 里，不在这里重复。
- 待处理项（第 5.3、14.7 节）：处理时锁行读运行，写回剩下的待处理项和处理结果；全部处理完时
  同一条语句改回 running、写心跳，等引擎恢复认领（engine/runs.py 的 claim_resume）。
- 在引擎之外改状态也是带条件的 UPDATE（… WHERE status IN 原状态）：和引擎并发时只有一方成功。
- 时间用数据库的 now()：引擎的心跳也是，巡检按同一个时钟比较。
- 函数只执行语句、不提交，事务由调用方管。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Any

from sqlalchemy import (
    ColumnElement,
    DateTime,
    Row,
    and_,
    delete,
    func,
    literal,
    not_,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent.enums import AgentKind
from app.core.errors import AppError
from app.core.pagination import CursorPayload, capped_count, decode_cursor, encode_cursor
from app.runtime.engine.pause_state import PENDING_STATE_KEY, RESOLUTIONS_STATE_KEY
from app.runtime.engine.runs import waiting_resume
from app.runtime.enums import ACTIVE_RUN_STATUSES, RunErrorCode, RunStatus, StepStatus
from app.runtime.tables import RunStepTable, RunTable

__all__ = [
    "EndedRun",
    "PendingWrite",
    "RunPage",
    "add_run",
    "count_active_debug_runs",
    "delete_excess_debug_runs",
    "delete_expired_runs",
    "fail_active_run",
    "fail_running_steps",
    "get_run",
    "get_run_outcome",
    "get_step",
    "has_foreign_session_runs",
    "interrupt_runs",
    "interrupt_stale_runs",
    "list_debug_runs",
    "list_due_paused_runs",
    "list_steps",
    "lock_debug_quota",
    "lock_run",
    "parse_uuid",
    "run_cursor",
    "write_pending",
]

_ACTIVE = tuple(status.value for status in ACTIVE_RUN_STATUSES)
_RUNNING = RunStatus.RUNNING.value
_PAUSED = RunStatus.PAUSED.value
# 清理时不动：还可能有进程在写它们
_BUSY = (RunStatus.RUNNING.value, RunStatus.PAUSED.value)
_INTERRUPTED = RunStatus.INTERRUPTED.value
_FAILED = RunStatus.FAILED.value
_INTERRUPTED_CODE = RunErrorCode.INTERRUPTED.value
# 运行结束时还开着的步骤：并行分支里可能有一个在等确认，别的还在跑
_OPEN_STEPS = (StepStatus.RUNNING.value, StepStatus.PAUSED.value)
# 同一个人发起调试运行时串行：数完再插入，并发的请求不会一起越过上限
_DEBUG_QUOTA_LOCK = "runtime.debug_quota"

# 列表和终态合成只取这些列：state 里有整份快照，按行读太重
_LIST_COLUMNS = (
    RunTable.id,
    RunTable.debug_session_id,
    RunTable.debug_mode,
    RunTable.debug_node_id,
    RunTable.base_run_id,
    RunTable.status,
    RunTable.usage,
    RunTable.created_at,
    RunTable.started_at,
    RunTable.ended_at,
)
_OUTCOME_COLUMNS = (
    RunTable.id,
    RunTable.kind,
    RunTable.status,
    RunTable.answer,
    RunTable.outputs,
    RunTable.usage,
    RunTable.error_code,
    RunTable.error_message,
    RunTable.error_node_id,
    RunTable.created_at,
    RunTable.started_at,
    RunTable.ended_at,
)


@dataclass(frozen=True, slots=True)
class EndedRun:
    """在引擎之外结束的一次运行（巡检、停机、投递失败），发终态事件用。"""

    id: uuid.UUID
    node_id: str | None


@dataclass(frozen=True, slots=True)
class PendingWrite:
    """处理待处理项后写回的：剩下的待处理项（5.3 的数组）、到目前为止的全部处理结果、
    剩下的里最早的截止时间。没有剩下的就是全部处理完了，同时改回 running。"""

    pending: list[dict[str, Any]]
    resolutions: Mapping[str, Any]
    deadline: datetime | None

    @property
    def resumes(self) -> bool:
        return not self.pending


@dataclass(frozen=True, slots=True)
class RunPage:
    rows: list[RunTable]
    has_more: bool
    total: int
    total_capped: bool


def parse_uuid(raw: str | None) -> uuid.UUID | None:
    """路径、查询参数和任务参数里的 id 不是合法 UUID 时按不存在处理。"""
    if raw is None:
        return None
    try:
        return uuid.UUID(raw)
    except (ValueError, TypeError, AttributeError):
        return None


# ---------------------------------------------------------------- 调试运行


async def lock_debug_quota(session: AsyncSession, user_id: str) -> None:
    """事务级咨询锁，提交或回滚时释放。"""
    key = func.hashtextextended(f"{_DEBUG_QUOTA_LOCK}:{user_id}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(key)))


async def count_active_debug_runs(session: AsyncSession, user_id: str) -> int:
    """这个人所有智能体上 queued、running 的调试运行。"""
    stmt = (
        select(func.count())
        .select_from(RunTable)
        .where(
            RunTable.created_by == user_id,
            RunTable.debug.is_(True),
            RunTable.status.in_(_ACTIVE),
        )
    )
    return int((await session.execute(stmt)).scalar_one())


async def has_foreign_session_runs(
    session: AsyncSession, debug_session_id: uuid.UUID, *, user_id: str, agent_id: uuid.UUID
) -> bool:
    """调试会话里有没有别人、或别的智能体的运行：有就不能沿用，免得把别人的历史带进来。"""
    stmt = (
        select(RunTable.id)
        .where(
            RunTable.debug_session_id == debug_session_id,
            or_(RunTable.created_by != user_id, RunTable.agent_id != agent_id),
        )
        .limit(1)
    )
    return (await session.execute(stmt)).first() is not None


async def add_run(session: AsyncSession, row: RunTable) -> RunTable:
    """只 flush：步骤要等运行落库以后再加（表之间没有 relationship，同一次 flush 会排错顺序）。"""
    session.add(row)
    await session.flush()
    return row


def run_cursor(row: RunTable) -> str:
    return encode_cursor(CursorPayload(sort_value=row.created_at.isoformat(), id=str(row.id)))


def _invalid_cursor() -> AppError:
    """游标能解码、但排序键不合法时，和 decode_cursor 报同样的错。"""
    return AppError(
        status_code=HTTPStatus.BAD_REQUEST,
        code="INVALID_CURSOR",
        title="分页游标无效",
        detail="无法解析请求传入的分页 cursor 参数",
    )


def _after_cursor(cursor: str) -> ColumnElement[bool]:
    payload = decode_cursor(cursor)
    try:
        at = datetime.fromisoformat(payload.sort_value)
        row_id = uuid.UUID(payload.id)
    except ValueError as exc:
        raise _invalid_cursor() from exc
    # 右侧按列的类型绑定：uuid 列不能和按字符串绑定的参数比较
    boundary = tuple_(literal(at, DateTime(timezone=True)), literal(row_id, UUID(as_uuid=True)))
    return tuple_(RunTable.created_at, RunTable.id) < boundary


async def list_debug_runs(
    session: AsyncSession,
    *,
    agent_id: uuid.UUID,
    user_id: str,
    debug_session_id: uuid.UUID | None,
    cursor: str | None,
    limit: int,
) -> RunPage:
    """自己在这个智能体上的调试运行，新的在前；多取 1 条判断 has_more，total 不受游标影响。"""
    conditions: list[ColumnElement[bool]] = [
        RunTable.agent_id == agent_id,
        RunTable.created_by == user_id,
        RunTable.debug.is_(True),
    ]
    if debug_session_id is not None:
        conditions.append(RunTable.debug_session_id == debug_session_id)
    total, capped = await capped_count(session, select(RunTable.id).where(*conditions))
    stmt = select(RunTable).options(load_only(*_LIST_COLUMNS)).where(*conditions)
    if cursor is not None:
        stmt = stmt.where(_after_cursor(cursor))
    stmt = stmt.order_by(RunTable.created_at.desc(), RunTable.id.desc()).limit(limit + 1)
    rows = list((await session.execute(stmt)).scalars().all())
    return RunPage(rows[:limit], len(rows) > limit, total, capped)


# ---------------------------------------------------------------- 运行与步骤


async def get_run(session: AsyncSession, run_id: uuid.UUID) -> RunTable | None:
    return await session.get(RunTable, run_id)


async def get_run_outcome(session: AsyncSession, run_id: uuid.UUID) -> RunTable | None:
    """合成终态事件要的列，不读 state。"""
    stmt = select(RunTable).options(load_only(*_OUTCOME_COLUMNS)).where(RunTable.id == run_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_steps(session: AsyncSession, run_id: uuid.UUID) -> list[RunStepTable]:
    stmt = (
        select(RunStepTable)
        .where(RunStepTable.run_id == run_id)
        .order_by(RunStepTable.started_at, RunStepTable.id)
    )
    return list((await session.execute(stmt)).scalars().all())


async def get_step(
    session: AsyncSession, run_id: uuid.UUID, step_id: uuid.UUID
) -> RunStepTable | None:
    stmt = select(RunStepTable).where(RunStepTable.id == step_id, RunStepTable.run_id == run_id)
    return (await session.execute(stmt)).scalar_one_or_none()


# ---------------------------------------------------------------- 待处理项


async def lock_run(
    session: AsyncSession, run_id: uuid.UUID, *, skip_locked: bool = False
) -> tuple[RunTable, datetime] | None:
    """锁行读运行，连同数据库此刻的时间（和巡检比截止时间用同一个时钟）。

    skip_locked 时别人正锁着就当没有（巡检跳过正在被处理的运行）。会话里已有的对象按库里的值刷新。
    """
    stmt = (
        select(RunTable, func.now())
        .where(RunTable.id == run_id)
        .with_for_update(of=RunTable, skip_locked=skip_locked)
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(stmt)).one_or_none()
    return None if row is None else (row[0], row[1])


async def write_pending(session: AsyncSession, run_id: uuid.UUID, write: PendingWrite) -> bool:
    """写回 state.pending、state.resolutions 和最早的截止时间，只改 paused 的运行。

    全部处理完时同一条语句改为 running、写心跳（ck_run_running_heartbeat）。改不到返回 False。
    """
    patch = {PENDING_STATE_KEY: write.pending, RESOLUTIONS_STATE_KEY: dict(write.resolutions)}
    values: dict[str, Any] = {
        "state": RunTable.state.op("||")(literal(patch, JSONB)),
        "pending_deadline_at": write.deadline,
    }
    if write.resumes:
        values.update(status=_RUNNING, heartbeat_at=func.now())
    stmt = (
        update(RunTable)
        .where(RunTable.id == run_id, RunTable.status == _PAUSED)
        .values(values)
        .returning(RunTable.id)
        .execution_options(synchronize_session=False)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def list_due_paused_runs(session: AsyncSession, *, limit: int) -> list[uuid.UUID]:
    """有待处理项到了截止时间的暂停运行（巡检），截止早的在前。

    SKIP LOCKED：正在被接口处理、或被另一个巡检取走的跳过，下一分钟再看。
    """
    stmt = (
        select(RunTable.id)
        .where(RunTable.status == _PAUSED, RunTable.pending_deadline_at <= func.now())
        .order_by(RunTable.pending_deadline_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return list((await session.execute(stmt)).scalars().all())


# ---------------------------------------------------------------- 在引擎之外结束运行


def _ended(rows: Sequence[Row[uuid.UUID, str | None]]) -> list[EndedRun]:
    return [EndedRun(id=row.id, node_id=row.error_node_id) for row in rows]


async def interrupt_stale_runs(
    session: AsyncSession,
    *,
    heartbeat_timeout: timedelta,
    queued_debug_timeout: timedelta,
    limit: int,
    message: str,
) -> list[EndedRun]:
    """失联的运行：心跳超时的 running，以及一直没启动的 queued。

    - 对话型建好就在 api 进程里启动，过了心跳超时还是 queued，说明那个进程已经没了；
    - 任务型在 worker 队列里排队，只有调试运行排得太久才算丢失：它占着本人的并发名额。
    - 待处理项处理完、改回 running 等恢复认领的（state.paused 还在）：恢复可能要在 worker
      队列里排队，和排队的调试运行一样按 queued_debug_timeout 算，认领以后照常按心跳。
    SKIP LOCKED：两个巡检同时跑时各取各的。
    """
    queued = RunTable.status == RunStatus.QUEUED.value
    running = RunTable.status == _RUNNING
    heartbeat_before = func.now() - heartbeat_timeout
    waiting = waiting_resume()
    stale = or_(
        and_(running, not_(waiting), RunTable.heartbeat_at < heartbeat_before),
        and_(running, waiting, RunTable.heartbeat_at < func.now() - queued_debug_timeout),
        and_(queued, RunTable.kind == AgentKind.CHAT.value, RunTable.created_at < heartbeat_before),
        and_(
            queued,
            RunTable.debug.is_(True),
            RunTable.created_at < func.now() - queued_debug_timeout,
        ),
    )
    picked = (
        select(RunTable.id)
        .where(stale)
        .order_by(RunTable.created_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return await _interrupt(session, RunTable.id.in_(picked.scalar_subquery()), message)


async def interrupt_runs(
    session: AsyncSession, run_ids: Sequence[uuid.UUID], *, message: str
) -> list[EndedRun]:
    """api 进程退出时，把自己还没跑完的运行标为中断。"""
    if not run_ids:
        return []
    return await _interrupt(session, RunTable.id.in_(list(run_ids)), message)


async def _interrupt(
    session: AsyncSession, picked: ColumnElement[bool], message: str
) -> list[EndedRun]:
    stmt = (
        update(RunTable)
        .where(picked, RunTable.status.in_(_ACTIVE))
        .values(
            status=_INTERRUPTED,
            error_code=_INTERRUPTED_CODE,
            error_message=message,
            ended_at=func.now(),
        )
        .returning(RunTable.id, RunTable.error_node_id)
        .execution_options(synchronize_session=False)
    )
    rows = (await session.execute(stmt)).all()
    return _ended(rows)


async def fail_active_run(
    session: AsyncSession, run_id: uuid.UUID, *, code: RunErrorCode, message: str
) -> EndedRun | None:
    """投递失败、引擎异常退出时兜底：还在 queued、running 的才改。"""
    stmt = (
        update(RunTable)
        .where(RunTable.id == run_id, RunTable.status.in_(_ACTIVE))
        .values(status=_FAILED, error_code=code.value, error_message=message, ended_at=func.now())
        .returning(RunTable.id, RunTable.error_node_id)
        .execution_options(synchronize_session=False)
    )
    rows = (await session.execute(stmt)).all()
    ended = _ended(rows)
    return ended[0] if ended else None


async def fail_running_steps(
    session: AsyncSession, run_ids: Sequence[uuid.UUID], *, code: RunErrorCode, message: str
) -> int:
    """运行结束时还开着（running、paused）的步骤标 failed（第 5.2 节）。"""
    if not run_ids:
        return 0
    stmt = (
        update(RunStepTable)
        .where(RunStepTable.run_id.in_(list(run_ids)), RunStepTable.status.in_(_OPEN_STEPS))
        .values(
            status=StepStatus.FAILED.value,
            error_code=code.value,
            error_message=message,
            ended_at=func.now(),
        )
        .returning(RunStepTable.id)
        .execution_options(synchronize_session=False)
    )
    return len((await session.execute(stmt)).scalars().all())


# ---------------------------------------------------------------- 清理（第 11.5 节）


def _retained_kinds() -> ColumnElement[bool]:
    """调试运行和任务型运行；对话型正式运行跟随会话（M5），不在这里删。"""
    return or_(RunTable.debug.is_(True), RunTable.kind == AgentKind.TASK.value)


async def delete_expired_runs(session: AsyncSession, *, before: datetime, limit: int) -> int:
    """删一批 before 之前建的运行，步骤随外键级联删除；返回删掉的条数。"""
    picked = (
        select(RunTable.id)
        .where(RunTable.created_at < before, _retained_kinds(), RunTable.status.not_in(_BUSY))
        .limit(limit)
    )
    stmt = delete(RunTable).where(RunTable.id.in_(picked.scalar_subquery())).returning(RunTable.id)
    return len((await session.execute(stmt)).scalars().all())


async def delete_excess_debug_runs(session: AsyncSession, *, keep: int, limit: int) -> int:
    """每个智能体只留最近 keep 次调试运行，多出来的删一批；返回删掉的条数。"""
    rank = (
        func.row_number()
        .over(
            partition_by=RunTable.agent_id,
            order_by=(RunTable.created_at.desc(), RunTable.id.desc()),
        )
        .label("rank")
    )
    ranked = select(RunTable.id, RunTable.status, rank).where(RunTable.debug.is_(True)).subquery()
    # 还在跑的排在前面也不删，也不占这一批的名额
    picked = (
        select(ranked.c.id).where(ranked.c.rank > keep, ranked.c.status.not_in(_BUSY)).limit(limit)
    )
    stmt = (
        delete(RunTable)
        .where(RunTable.id.in_(picked.scalar_subquery()), RunTable.status.not_in(_BUSY))
        .returning(RunTable.id)
    )
    return len((await session.execute(stmt)).scalars().all())
