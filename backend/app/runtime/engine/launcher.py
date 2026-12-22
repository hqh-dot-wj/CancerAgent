"""开始与取消（docs/design/agent-v1.md 第 14.1、14.8、14.9、15.1 节）。

engine.start、engine.cancel 的实现。

start 的顺序：
1. 认领运行：带条件的 UPDATE，queued 或还没被认领的 running → running，
   同一条语句写 started_at、heartbeat_at；认领不到直接返回；
2. 准备：快照、运行时复查、发起人、调试会话的历史和会话变量，编译执行计划、初始化变量池，
   不通过就让运行失败、发 run.error；
3. 发 run.start，开始调度；后台巡视取消标记、写步骤、写心跳；
4. 结束：先把步骤写完，再用带条件的 UPDATE 写终态（连同变量池 state.pool、图上的进度
   state.graph），成功了才发 run.end 或 run.error，最后让事件流过期；不是调试运行时，
   把没检索到的查询报给知识库（新开会话，失败只记日志）。
进程退出时协程被取消：把运行标为中断、发 run.error，不等巡检。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, Literal

from app.agent.enums import AgentKind
from app.knowledge.retrieval import report_missed_query
from app.runtime.engine.context import NodeError
from app.runtime.engine.events import (
    RunEndData,
    RunErrorData,
    RunEventName,
    RunStartData,
    RunUsage,
)
from app.runtime.engine.execution import (
    ExecutionLimits,
    RunExecution,
    RunResult,
    RunServices,
    RunSpec,
)
from app.runtime.engine.node_context import MissedQuery
from app.runtime.engine.prepare import PreparedRun, SetupError, prepare_run
from app.runtime.engine.progress import GRAPH_STATE_KEY
from app.runtime.engine.publisher import EventPublisher
from app.runtime.engine.runs import (
    CONVERSATION_STATE_KEY,
    POOL_STATE_KEY,
    ClaimedRun,
    RunEnding,
    cancel_idle_run,
    claim_run,
    finish_run,
    mark_interrupted,
)
from app.runtime.engine.scheduler import INTERNAL_MESSAGE
from app.runtime.engine.steps import StepBuffer
from app.runtime.engine.supervisor import Supervisor, supervising
from app.runtime.enums import RETRYABLE_RUN_ERRORS, RunErrorCode, RunStatus
from app.runtime.nodes import executor_for

if TYPE_CHECKING:
    from app.runtime.engine import EngineDeps

__all__ = ["cancel_run", "start_run"]

logger = logging.getLogger("app.runtime.engine")


async def start_run(run_id: uuid.UUID, deps: EngineDeps) -> None:
    claimed = await claim_run(deps.session_factory, run_id)
    if claimed is None:
        logger.info("运行不用执行（不存在、已结束或已被认领）：%s", run_id)
        return
    publisher = EventPublisher(deps.events, str(run_id))
    steps = StepBuffer(deps.session_factory, max_io_bytes=deps.settings.runtime_step_io_max_bytes)
    try:
        await _execute(claimed, deps, publisher, steps)
    except asyncio.CancelledError:
        await asyncio.shield(_interrupt(claimed, deps, publisher, steps))
        raise
    except Exception:
        logger.exception("运行出错：%s", run_id)
        await _fail(
            claimed, deps, publisher, NodeError(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE)
        )


async def cancel_run(run_id: uuid.UUID, deps: EngineDeps) -> None:
    """写取消标记；queued、paused 的运行直接改为 cancelled 并发 run.end。

    running 的运行由引擎看到标记后自己结束。
    """
    await deps.events.request_cancel(str(run_id))
    idle = await cancel_idle_run(deps.session_factory, run_id)
    if idle is None:
        return
    publisher = EventPublisher(deps.events, str(run_id))
    elapsed_ms = int(idle.usage.get("active_ms") or 0)
    end = RunEndData(status="cancelled", usage=_event_usage(idle.usage), elapsed_ms=elapsed_ms)
    await publisher.publish(RunEventName.RUN_END, end)
    await publisher.expire()


async def _execute(
    claimed: ClaimedRun, deps: EngineDeps, publisher: EventPublisher, steps: StepBuffer
) -> None:
    try:
        prepared = await prepare_run(claimed, deps)
    except SetupError as exc:
        await _fail(claimed, deps, publisher, exc.error)
        return
    services = RunServices(
        publisher=publisher,
        steps=steps,
        model_hub=deps.model_hub,
        retrieval=deps.retrieval,
        executors=executor_for,
    )
    execution = RunExecution(_spec(prepared, deps), services)
    await publisher.publish(RunEventName.RUN_START, _start_event(claimed))
    if await _cancel_requested(deps, claimed.id):
        execution.cancel()
    supervisor = Supervisor(
        run_id=claimed.id,
        events=deps.events,
        steps=steps,
        session_factory=deps.session_factory,
        heartbeat_seconds=deps.settings.runtime_heartbeat_interval_seconds,
        control=execution,
    )
    async with supervising(supervisor):
        result = await execution.execute()
    await _finish(claimed, deps, (publisher, steps), result)


def _spec(prepared: PreparedRun, deps: EngineDeps) -> RunSpec:
    limits = prepared.snapshot.limits
    return RunSpec(
        run_id=prepared.run.id,
        meta=prepared.meta,
        plan=prepared.plan,
        pool=prepared.pool,
        history=prepared.history,
        resume=prepared.resume,
        limits=ExecutionLimits(
            max_parallel=deps.settings.runtime_max_parallel_nodes,
            max_node_executions=limits.max_node_executions,
            timeout_seconds=limits.timeout_seconds,
            max_run_tokens=limits.max_run_tokens,
        ),
    )


def _start_event(claimed: ClaimedRun) -> RunStartData:
    version_id = claimed.agent_version_id
    return RunStartData(
        run_id=str(claimed.id),
        agent_id=str(claimed.agent_id),
        agent_version_id=None if version_id is None else str(version_id),
        kind=claimed.kind,
        debug=claimed.debug,
    )


async def _cancel_requested(deps: EngineDeps, run_id: uuid.UUID) -> bool:
    """认领前就取消了的对话型运行（建出来就是 running）：一个节点都不跑。"""
    try:
        return await deps.events.is_cancelled(str(run_id))
    except Exception:
        logger.warning("查取消标记失败：run=%s", run_id, exc_info=True)
        return False


async def _flush(steps: StepBuffer) -> None:
    try:
        await steps.flush()
    except Exception:
        logger.warning("结束时写步骤失败", exc_info=True)


def _event_usage(usage: Mapping[str, Any]) -> RunUsage:
    return RunUsage(
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cost_cny=float(usage.get("cost_cny") or 0.0),
    )


def _ending(result: RunResult) -> RunEnding:
    state: dict[str, Any] = {POOL_STATE_KEY: result.pool}
    if result.progress is not None:
        state[GRAPH_STATE_KEY] = result.progress.to_state()
    if result.conversation is not None:
        state[CONVERSATION_STATE_KEY] = result.conversation
    error = result.error
    return RunEnding(
        status=result.status,
        usage=result.usage,
        state=state,
        answer=result.answer,
        outputs=result.outputs,
        error_code=None if error is None else error.code,
        error_message=None if error is None else error.message,
        error_node_id=result.error_node_id,
    )


def _terminal_event(
    kind: AgentKind, result: RunResult
) -> tuple[RunEventName, RunEndData | RunErrorData]:
    error = result.error
    if result.status == RunStatus.FAILED and error is not None:
        return RunEventName.RUN_ERROR, RunErrorData(
            status="failed",
            code=error.code,
            message=error.message,
            retryable=error.code in RETRYABLE_RUN_ERRORS,
            node_id=result.error_node_id,
        )
    status: Literal["succeeded", "cancelled"] = (
        "cancelled" if result.status == RunStatus.CANCELLED else "succeeded"
    )
    return RunEventName.RUN_END, RunEndData(
        status=status,
        answer=result.answer if kind == AgentKind.CHAT else None,
        outputs=result.outputs,
        usage=_event_usage(result.usage),
        elapsed_ms=result.elapsed_ms,
    )


async def _finish(
    claimed: ClaimedRun,
    deps: EngineDeps,
    outlets: tuple[EventPublisher, StepBuffer],
    result: RunResult,
) -> None:
    publisher, steps = outlets
    await _flush(steps)
    if await finish_run(deps.session_factory, claimed.id, _ending(result)):
        await publisher.publish(*_terminal_event(claimed.kind, result))
    else:
        logger.info("运行已在别处结束，不再写终态：%s", claimed.id)
    await publisher.expire()
    if not claimed.debug:
        await _report_missed(deps, result.missed)


async def _fail(
    claimed: ClaimedRun, deps: EngineDeps, publisher: EventPublisher, error: NodeError
) -> None:
    """还没开始调度就失败：没有步骤，用量为零。"""
    result = RunResult(status=RunStatus.FAILED, usage={}, elapsed_ms=0, pool={}, error=error)
    ending = _ending(result)
    try:
        written = await finish_run(deps.session_factory, claimed.id, ending)
    except Exception:
        logger.exception("写运行失败状态出错：%s", claimed.id)
        return
    if written:
        await publisher.publish(*_terminal_event(claimed.kind, result))
    await publisher.expire()


async def _interrupt(
    claimed: ClaimedRun, deps: EngineDeps, publisher: EventPublisher, steps: StepBuffer
) -> None:
    """进程退出时把运行标为中断（第 14.9 节）：步骤先写完，还开着的步骤一并标为失败。"""
    await _flush(steps)
    try:
        marked = await mark_interrupted(deps.session_factory, claimed.id)
    except Exception:
        logger.exception("标记运行中断失败，等巡检处理：%s", claimed.id)
        return
    if marked:
        error = RunErrorData(
            status="interrupted",
            code=RunErrorCode.INTERRUPTED,
            message="运行所在的进程退出，运行被中断",
            retryable=True,
        )
        await publisher.publish(RunEventName.RUN_ERROR, error)
        await publisher.expire()


def _knowledge_ids(kb_ids: Iterable[str]) -> list[uuid.UUID]:
    found: list[uuid.UUID] = []
    for kb_id in kb_ids:
        try:
            found.append(uuid.UUID(kb_id))
        except ValueError:
            logger.warning("知识库 ID 不是 UUID，不上报：%s", kb_id)
    return found


async def _report_missed(deps: EngineDeps, missed: Iterable[MissedQuery]) -> None:
    """没检索到的查询报给知识库的待优化问题池（第 15.1 节）：运行结束后再报，同一查询只报一次。"""
    unique = list(dict.fromkeys(missed))
    if not unique:
        return
    try:
        async with deps.session_factory() as session:
            for kb_ids, query in unique:
                await report_missed_query(session, kb_ids=_knowledge_ids(kb_ids), query=query)
            await session.commit()
    except Exception:
        logger.warning("上报没检索到的查询失败：%d 条", len(unique), exc_info=True)
