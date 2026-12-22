"""运行行的读写（docs/design/agent-v1.md 第 5.1、11.3、14.1、14.8、14.9 节）。

- 状态的每次转换都是带条件的 UPDATE（… WHERE status = 原状态），并发时只有一方成功；
  改成 running 的同一条语句里写 heartbeat_at（表上的 ck_run_running_heartbeat）。
- 认领：引擎开始执行时在 state 里写 engine 标记。任务型从 queued 认领；对话型的运行建出来就是
  running（带心跳），没有标记的才能认领。消息重投、重复调用都只有第一次能认领到。
- 时间用数据库的 now()：心跳和巡检按同一个时钟比较。
- 会话变量（对话型）：运行成功时存在 state.conversation；调试运行开始时取同一调试会话里
  最近一次成功的完整运行（mode = full）的这个值，历史也只取成功的完整运行（第 17 节）。
- 结束时变量池存在 state.pool、图上的进度存在 state.graph，「从这里往下跑」据此建起点。
- 接口层建调试运行时写的键：snapshot（临时快照）、node_inputs（单节点试跑）、resume（从这里往下跑
  的起点）。其余的键归引擎。
- 暂停（第 14.7 节）：running → paused，同一条语句写用量、最早的截止时间和 state 里暂停的现场
  （键见 engine/pause_state.py）。待处理项全部处理完时由接口或巡检改回 running
  （runtime/pending.py），这时 state.paused 还在；恢复认领清掉它（置为 null），
  同一次恢复只有一方认领到。
- 取消 paused 的运行：待处理项、暂停的现场一并清掉。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import case, func, literal, null, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.enums import AgentKind
from app.runtime.engine.context import HistoryTurn, NodeError
from app.runtime.engine.pause_state import (
    PAUSED_STATE_KEY,
    PENDING_STATE_KEY,
    RESOLUTIONS_STATE_KEY,
)
from app.runtime.engine.progress import RESUME_STATE_KEY
from app.runtime.enums import DebugMode, RunErrorCode, RunStatus, StepStatus
from app.runtime.tables import RunStepTable, RunTable

__all__ = [
    "CONVERSATION_STATE_KEY",
    "ENGINE_STATE_KEY",
    "HISTORY_MAX_TURNS",
    "NODE_INPUTS_STATE_KEY",
    "POOL_STATE_KEY",
    "SNAPSHOT_STATE_KEY",
    "ClaimedRun",
    "IdleCancel",
    "ResumedRun",
    "RunEnding",
    "RunParking",
    "cancel_idle_run",
    "claim_resume",
    "claim_run",
    "fail_open_run",
    "finish_run",
    "load_debug_conversation",
    "load_debug_history",
    "mark_interrupted",
    "pause_run",
    "touch_heartbeat",
    "waiting_resume",
]

ENGINE_STATE_KEY = "engine"
POOL_STATE_KEY = "pool"
CONVERSATION_STATE_KEY = "conversation"
SNAPSHOT_STATE_KEY = "snapshot"
NODE_INPUTS_STATE_KEY = "node_inputs"
# 调试运行的历史：同一调试会话里此前成功的运行，最多这么多轮（第 17 节）
HISTORY_MAX_TURNS = 20
INTERRUPTED_MESSAGE = "运行所在的进程退出，运行被中断"

_RUNNING = RunStatus.RUNNING.value
_PAUSED = RunStatus.PAUSED.value
_CLAIMABLE = (RunStatus.QUEUED.value, _RUNNING)
_IDLE = (RunStatus.QUEUED.value, _PAUSED)
_OPEN_STEPS = (StepStatus.RUNNING.value, StepStatus.PAUSED.value)
# 取消 paused 的运行时清掉的键
_PAUSE_CLEARED: Mapping[str, Any] = {
    PENDING_STATE_KEY: [],
    PAUSED_STATE_KEY: None,
    RESOLUTIONS_STATE_KEY: None,
}
# 恢复认领时清掉的键：paused 置为 null 就是认领标记
_RESUME_CLAIMED: Mapping[str, Any] = {PAUSED_STATE_KEY: None, RESOLUTIONS_STATE_KEY: None}
_JSON_OBJECT = "object"


@dataclass(frozen=True, slots=True)
class ClaimedRun:
    """认领到的运行：引擎需要的列，脱离会话以后照样能用。"""

    id: uuid.UUID
    agent_id: uuid.UUID
    agent_version_id: uuid.UUID | None
    kind: AgentKind
    debug: bool
    debug_session_id: uuid.UUID | None
    conversation_id: uuid.UUID | None
    created_by: str
    inputs: Mapping[str, Any]
    snapshot: Mapping[str, Any] | None  # 调试运行的临时快照（state.snapshot）
    created_at: datetime
    debug_mode: DebugMode | None = None
    debug_node_id: str | None = None
    # 单节点试跑填的值（state.node_inputs），键是「命名空间.名字」
    node_inputs: Mapping[str, Any] = field(default_factory=dict)
    # 从这里往下跑的起点（state.resume），由 engine/progress.py 的 ResumePoint 解析
    resume: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class RunEnding:
    """结束时写回运行的字段。state 只合并给出的键，调试运行的快照等原有内容不动。"""

    status: RunStatus
    usage: Mapping[str, Any]
    state: Mapping[str, Any]
    answer: str | None = None
    outputs: Mapping[str, Any] | None = None
    error_code: RunErrorCode | None = None
    error_message: str | None = None
    error_node_id: str | None = None


@dataclass(frozen=True, slots=True)
class IdleCancel:
    """直接取消掉的 queued 或 paused 运行。"""

    kind: AgentKind
    usage: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class RunParking:
    """暂停时写回运行的字段。state 只合并给出的键：pool、graph、pending、paused、resolutions。"""

    usage: Mapping[str, Any]
    state: Mapping[str, Any]
    deadline: datetime | None


@dataclass(frozen=True, slots=True)
class ResumedRun:
    """恢复认领到的运行：state、usage 是认领前的整份（暂停的现场、处理结果、变量池、进度、用量）。

    run 是引擎要的列，同开始时认领到的。
    """

    run: ClaimedRun
    state: Mapping[str, Any]
    usage: Mapping[str, Any]


def _merge_state(patch: Mapping[str, Any]) -> Any:
    return RunTable.state.op("||")(literal(dict(patch), JSONB))


def waiting_resume() -> Any:
    """待处理项处理完、改回 running、还没被恢复认领：state.paused 还是对象。"""
    kind = func.coalesce(func.jsonb_typeof(RunTable.state[PAUSED_STATE_KEY]), "")
    return kind == _JSON_OBJECT


_CLAIMED_COLUMNS = (
    RunTable.id,
    RunTable.agent_id,
    RunTable.agent_version_id,
    RunTable.kind,
    RunTable.debug,
    RunTable.debug_session_id,
    RunTable.conversation_id,
    RunTable.created_by,
    RunTable.inputs,
    RunTable.state,
    RunTable.created_at,
    RunTable.debug_mode,
    RunTable.debug_node_id,
)


def _claimed(row: Any) -> ClaimedRun:
    state = row.state or {}
    node_inputs = state.get(NODE_INPUTS_STATE_KEY)
    return ClaimedRun(
        id=row.id,
        agent_id=row.agent_id,
        agent_version_id=row.agent_version_id,
        kind=AgentKind(row.kind),
        debug=row.debug,
        debug_session_id=row.debug_session_id,
        conversation_id=row.conversation_id,
        created_by=row.created_by,
        inputs=row.inputs or {},
        snapshot=state.get(SNAPSHOT_STATE_KEY),
        created_at=row.created_at,
        debug_mode=DebugMode(row.debug_mode) if row.debug_mode else None,
        debug_node_id=row.debug_node_id,
        node_inputs=node_inputs if isinstance(node_inputs, dict) else {},
        resume=state.get(RESUME_STATE_KEY),
    )


async def claim_run(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> ClaimedRun | None:
    """认领不到（不存在、已经结束、已被认领）时返回 None。"""
    stmt = (
        update(RunTable)
        .where(
            RunTable.id == run_id,
            RunTable.status.in_(_CLAIMABLE),
            RunTable.state[ENGINE_STATE_KEY].is_(None),
        )
        .values(
            status=_RUNNING,
            started_at=func.now(),
            heartbeat_at=func.now(),
            state=_merge_state({ENGINE_STATE_KEY: {"claimed": True}}),
        )
        .returning(*_CLAIMED_COLUMNS)
        .execution_options(synchronize_session=False)
    )
    async with session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
        await session.commit()
    return None if row is None else _claimed(row)


async def claim_resume(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> ResumedRun | None:
    """恢复认领：待处理项处理完、改回 running 的运行，清掉 state.paused、写心跳。

    认领不到（不存在、不在等恢复、已被认领）时返回 None。先锁行再改，读到的是认领前的 state。
    """
    stmt = (
        select(*_CLAIMED_COLUMNS, RunTable.usage)
        .where(RunTable.id == run_id, RunTable.status == _RUNNING, waiting_resume())
        .with_for_update()
    )
    claim = (
        update(RunTable)
        .where(RunTable.id == run_id)
        .values(heartbeat_at=func.now(), state=_merge_state(_RESUME_CLAIMED))
        .execution_options(synchronize_session=False)
    )
    async with session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
        if row is not None:
            await session.execute(claim)
        await session.commit()
    if row is None:
        return None
    return ResumedRun(run=_claimed(row), state=row.state or {}, usage=row.usage or {})


async def pause_run(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID, parking: RunParking
) -> bool:
    """running → paused。

    返回 False 表示运行已经不是 running（被巡检标为中断等），调用方不再发事件。
    """
    stmt = (
        update(RunTable)
        .where(RunTable.id == run_id, RunTable.status == _RUNNING)
        .values(
            status=_PAUSED,
            usage=dict(parking.usage),
            state=_merge_state(parking.state),
            pending_deadline_at=parking.deadline,
        )
        .returning(RunTable.id)
        .execution_options(synchronize_session=False)
    )
    async with session_factory() as session:
        found = (await session.execute(stmt)).scalar_one_or_none()
        await session.commit()
    return found is not None


async def fail_open_run(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID, error: NodeError
) -> bool:
    """恢复时准备不了（快照没了、现场坏了）：running → failed，用量、变量池照旧，
    还开着的步骤（暂停中的那些）一并标 failed。返回 False 表示运行已经不是 running。"""
    stmt = (
        update(RunTable)
        .where(RunTable.id == run_id, RunTable.status == _RUNNING)
        .values(
            status=RunStatus.FAILED.value,
            ended_at=func.now(),
            error_code=error.code.value,
            error_message=error.message,
        )
        .returning(RunTable.id)
        .execution_options(synchronize_session=False)
    )
    async with session_factory() as session:
        found = (await session.execute(stmt)).scalar_one_or_none()
        if found is not None:
            await session.execute(
                _close_steps(run_id, StepStatus.FAILED, code=error.code, message=error.message)
            )
        await session.commit()
    return found is not None


async def finish_run(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID, ending: RunEnding
) -> bool:
    """running → 终态。

    返回 False 表示运行已经不是 running（被巡检标为中断等），调用方不再发事件。
    """
    stmt = (
        update(RunTable)
        .where(RunTable.id == run_id, RunTable.status == _RUNNING)
        .values(
            status=ending.status.value,
            ended_at=func.now(),
            answer=ending.answer,
            # JSONB 列写 Python 的 None 存成 JSON null，要 SQL NULL 得用 null()
            outputs=null() if ending.outputs is None else dict(ending.outputs),
            usage=dict(ending.usage),
            state=_merge_state(ending.state),
            error_code=None if ending.error_code is None else ending.error_code.value,
            error_message=ending.error_message,
            error_node_id=ending.error_node_id,
        )
        .returning(RunTable.id)
        .execution_options(synchronize_session=False)
    )
    async with session_factory() as session:
        found = (await session.execute(stmt)).scalar_one_or_none()
        await session.commit()
    return found is not None


async def touch_heartbeat(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> bool:
    """返回 False 表示运行已经不是 running：被巡检标为中断，或在别处结束了。"""
    stmt = (
        update(RunTable)
        .where(RunTable.id == run_id, RunTable.status == _RUNNING)
        .values(heartbeat_at=func.now())
        .returning(RunTable.id)
        .execution_options(synchronize_session=False)
    )
    async with session_factory() as session:
        found = (await session.execute(stmt)).scalar_one_or_none()
        await session.commit()
    return found is not None


async def cancel_idle_run(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> IdleCancel | None:
    """queued、paused 的运行直接改为 cancelled，还开着的步骤一并标为 cancelled；
    paused 的待处理项、暂停的现场一并清掉。

    运行不在这两种状态时返回 None：running 的由引擎看到取消标记后自己结束。
    """
    paused = RunTable.status == _PAUSED
    stmt = (
        update(RunTable)
        .where(RunTable.id == run_id, RunTable.status.in_(_IDLE))
        .values(
            status=RunStatus.CANCELLED.value,
            ended_at=func.now(),
            pending_deadline_at=None,
            state=case((paused, _merge_state(_PAUSE_CLEARED)), else_=RunTable.state),
        )
        .returning(RunTable.kind, RunTable.usage)
        .execution_options(synchronize_session=False)
    )
    async with session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
        if row is not None:
            await session.execute(_close_steps(run_id, StepStatus.CANCELLED))
        await session.commit()
    if row is None:
        return None
    return IdleCancel(kind=AgentKind(row.kind), usage=row.usage or {})


async def mark_interrupted(
    session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> bool:
    """进程正常退出时把自己正在跑的运行标为中断（第 14.9 节），不等巡检。"""
    stmt = (
        update(RunTable)
        .where(RunTable.id == run_id, RunTable.status == _RUNNING)
        .values(
            status=RunStatus.INTERRUPTED.value,
            ended_at=func.now(),
            error_code=RunErrorCode.INTERRUPTED.value,
            error_message=INTERRUPTED_MESSAGE,
        )
        .returning(RunTable.id)
        .execution_options(synchronize_session=False)
    )
    async with session_factory() as session:
        found = (await session.execute(stmt)).scalar_one_or_none()
        if found is not None:
            await session.execute(
                _close_steps(run_id, StepStatus.FAILED, code=RunErrorCode.INTERRUPTED)
            )
        await session.commit()
    return found is not None


def _close_steps(
    run_id: uuid.UUID,
    status: StepStatus,
    *,
    code: RunErrorCode | None = None,
    message: str = INTERRUPTED_MESSAGE,
) -> Any:
    values: dict[str, Any] = {"status": status.value, "ended_at": func.now()}
    if code is not None:
        values.update(error_code=code.value, error_message=message)
    return (
        update(RunStepTable)
        .where(RunStepTable.run_id == run_id, RunStepTable.status.in_(_OPEN_STEPS))
        .values(values)
        .execution_options(synchronize_session=False)
    )


def _same_debug_session(run: ClaimedRun, before: datetime | None = None) -> tuple[Any, ...]:
    """同一调试会话里此前成功的完整运行：同一个智能体、同一个人。

    单节点试跑、从这里往下跑不算会话的一轮（第 17 节）。before 给了就只取那之前建的。
    """
    common = (
        RunTable.debug_session_id == run.debug_session_id,
        RunTable.agent_id == run.agent_id,
        RunTable.created_by == run.created_by,
        RunTable.status == RunStatus.SUCCEEDED.value,
        RunTable.debug_mode == DebugMode.FULL.value,
        RunTable.id != run.id,
    )
    if before is not None:
        return (*common, RunTable.created_at < before)
    return (*common, RunTable.created_at <= run.created_at)


async def load_debug_history(
    session: AsyncSession, run: ClaimedRun, *, before: datetime | None = None
) -> tuple[HistoryTurn, ...]:
    """调试运行的历史（第 15.3、17 节），旧的在前；每轮是用户的 query 加上最后的 answer。

    从这里往下跑重跑的是基准运行那一轮，before 是那一轮的建立时间，历史只取它之前的。
    """
    if run.debug_session_id is None:
        return ()
    stmt = (
        select(RunTable.inputs, RunTable.answer)
        .where(*_same_debug_session(run, before))
        .order_by(RunTable.created_at.desc(), RunTable.id.desc())
        .limit(HISTORY_MAX_TURNS)
    )
    rows = (await session.execute(stmt)).all()
    turns = [
        HistoryTurn(query=str((inputs or {}).get("query") or ""), answer=answer or "")
        for inputs, answer in rows
    ]
    return tuple(reversed(turns))


async def load_debug_conversation(session: AsyncSession, run: ClaimedRun) -> dict[str, Any]:
    """同一调试会话里最近一次成功的完整运行结束时的会话变量；没有就是空的，按声明的默认值。"""
    if run.debug_session_id is None:
        return {}
    stmt = (
        select(RunTable.state[CONVERSATION_STATE_KEY])
        .where(*_same_debug_session(run))
        .order_by(RunTable.created_at.desc(), RunTable.id.desc())
        .limit(1)
    )
    found = (await session.execute(stmt)).scalar_one_or_none()
    return dict(found) if isinstance(found, dict) else {}
