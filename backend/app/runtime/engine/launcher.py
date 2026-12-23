"""开始与取消，以及开始、恢复共用的执行和收尾
（docs/design/agent-v1.md 第 14.1、14.7–14.9、15.1 节）。

engine.start、engine.cancel 的实现；恢复（engine.resume）的认领和准备在 resuming.py，
之后同样交给 drive。

start 的顺序：
1. 认领运行：带条件的 UPDATE，queued 或还没被认领的 running → running，
   同一条语句写 started_at、heartbeat_at；认领不到直接返回；
2. 准备：快照、运行时复查、发起人、调试会话的历史和会话变量，编译执行计划、初始化变量池，
   不通过就让运行失败、发 run.error；
3. 发 run.start，开始调度；后台巡视取消标记、写步骤、写心跳；
4. 结束：先把步骤写完，再用带条件的 UPDATE 写终态（连同变量池 state.pool、图上的进度
   state.graph），成功了才发 run.end 或 run.error，最后让事件流过期；不是调试运行时，
   把没检索到的查询报给知识库（新开会话，失败只记日志）；用了技能的，放开工作区（releasing.py）。
进程退出时协程被取消：把运行标为中断、发 run.error，不等巡检。

这一段以暂停结束时（第 14.7 节）：先把步骤写完，再用带条件的 UPDATE 改为 paused、
把现场存进 run.state，成功了才按顺序发 tool.confirm_required、human_input.required（每项一条），
保证客户端看到的待处理项都已经落库；事件流不过期（恢复后接着写），没检索到的查询等运行结束再报。
存的时候已经收到取消的，按 paused 直接取消、发 run.end。
恢复的一段不再发 run.start，恢复时准备不了按失败处理（用量照旧）。

子运行（第 28.5 节）：每次运行都装配 engine/children.py 的 EngineChildRuns。子运行建好行以后经
start_child 走同一条路（认领在 children.py，之后准备、执行、收尾在这里），结果交回调用方；
截止时间取它自己的超时和父运行剩下的时间中较早的一个，执行器包一层 no_pause，父节点被取消时
经 ChildControl 取消它。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

from app.agent.enums import AgentKind
from app.knowledge.retrieval import report_missed_query
from app.runtime.engine.children import ChildControl, EngineChildRuns, no_pause
from app.runtime.engine.context import NodeError
from app.runtime.engine.events import (
    PendingItem,
    RunEndData,
    RunErrorData,
    RunEventName,
    RunStartData,
    RunUsage,
    ToolConfirmationItem,
)
from app.runtime.engine.execution import (
    ExecutionLimits,
    RunExecution,
    RunResult,
    RunServices,
    RunSpec,
)
from app.runtime.engine.files import EngineRunFiles
from app.runtime.engine.node_context import MissedQuery
from app.runtime.engine.pause_state import PauseOutcome
from app.runtime.engine.prepare import PreparedRun, SetupError, prepare_run
from app.runtime.engine.progress import GRAPH_STATE_KEY
from app.runtime.engine.publisher import EventPublisher
from app.runtime.engine.releasing import release_ended, release_sessions
from app.runtime.engine.runs import (
    CONVERSATION_STATE_KEY,
    POOL_STATE_KEY,
    ClaimedRun,
    RunEnding,
    RunParking,
    cancel_idle_run,
    claim_run,
    fail_open_run,
    finish_run,
    mark_interrupted,
    pause_run,
)
from app.runtime.engine.scheduler import INTERNAL_MESSAGE
from app.runtime.engine.steps import StepBuffer
from app.runtime.engine.supervisor import Supervisor, supervising
from app.runtime.enums import RETRYABLE_RUN_ERRORS, RunErrorCode, RunStatus
from app.runtime.nodes import executor_for

if TYPE_CHECKING:
    from app.runtime.engine import EngineDeps

__all__ = [
    "Launch",
    "cancel_run",
    "drive",
    "parking",
    "pending_event",
    "start_child",
    "start_run",
]

logger = logging.getLogger("app.runtime.engine")

Prepare = Callable[[], Awaitable[PreparedRun]]


@dataclass(frozen=True, slots=True)
class Launch:
    """认领到的一段执行：从开始节点跑起，或者暂停后恢复（resumed）。child 只有子运行有。"""

    run: ClaimedRun
    prepare: Prepare
    resumed: bool = False
    child: ChildControl | None = None


async def start_run(run_id: uuid.UUID, deps: EngineDeps) -> bool:
    """认领不到（不存在、已结束、已被认领）返回 False。"""
    claimed = await claim_run(deps.session_factory, run_id)
    if claimed is None:
        return False
    await drive(Launch(claimed, lambda: prepare_run(claimed, deps)), deps)
    return True


async def start_child(claimed: ClaimedRun, deps: EngineDeps, control: ChildControl) -> RunResult:
    """子运行（children.py 建好行、认领到以后）：准备、执行、收尾，同 start。"""
    prepare = partial(prepare_run, claimed, deps, lineage=control.lineage)
    return await drive(Launch(claimed, prepare, child=control), deps)


async def drive(launch: Launch, deps: EngineDeps) -> RunResult:
    """跑一段：准备、调度、收尾，返回这一段的结果（子运行交回调用方）。

    进程退出时标为中断，没接住的异常按内部错误让运行失败。
    """
    claimed = launch.run
    publisher = EventPublisher(deps.events, str(claimed.id))
    steps = StepBuffer(deps.session_factory, max_io_bytes=deps.settings.runtime_step_io_max_bytes)
    try:
        return await _execute(launch, deps, (publisher, steps))
    except asyncio.CancelledError:
        await asyncio.shield(_interrupt(claimed, deps, publisher, steps))
        raise
    except Exception:
        logger.exception("运行出错：%s", claimed.id)
        error = NodeError(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE)
        return await _fail(launch, deps, publisher, error)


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
    await release_ended(run_id, deps)


async def _execute(
    launch: Launch, deps: EngineDeps, outlets: tuple[EventPublisher, StepBuffer]
) -> RunResult:
    claimed = launch.run
    publisher, steps = outlets
    try:
        prepared = await launch.prepare()
    except SetupError as exc:
        return await _fail(launch, deps, publisher, exc.error)
    execution = RunExecution(_spec(prepared, deps, launch.child), _services(launch, deps, outlets))
    if launch.child is not None:
        launch.child.attach(execution)
    if not launch.resumed:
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
    await _finish(claimed, deps, outlets, result)
    if result.pause is None:
        await release_sessions(claimed.id, prepared.snapshot.graph, deps.toolhub)
    return result


def _services(
    launch: Launch, deps: EngineDeps, outlets: tuple[EventPublisher, StepBuffer]
) -> RunServices:
    """子运行的执行器不能暂停；子运行里还能再调子运行，深度由 children.py 管。"""
    publisher, steps = outlets
    retention_days = deps.settings.runtime_run_file_retention_days
    return RunServices(
        publisher=publisher,
        steps=steps,
        model_hub=deps.model_hub,
        retrieval=deps.retrieval,
        toolhub=deps.toolhub,
        executors=executor_for if launch.child is None else no_pause(executor_for),
        children=EngineChildRuns(deps, start_child),
        files=EngineRunFiles(deps.session_factory, retention_days=retention_days),
    )


def _spec(prepared: PreparedRun, deps: EngineDeps, child: ChildControl | None) -> RunSpec:
    limits = prepared.snapshot.limits
    timeout = limits.timeout_seconds if child is None else child.timeout(limits.timeout_seconds)
    return RunSpec(
        run_id=prepared.run.id,
        meta=prepared.meta,
        plan=prepared.plan,
        pool=prepared.pool,
        history=prepared.history,
        resume=prepared.resume,
        carried=prepared.carried,
        limits=ExecutionLimits(
            max_parallel=deps.settings.runtime_max_parallel_nodes,
            max_node_executions=limits.max_node_executions,
            timeout_seconds=timeout,
            max_run_tokens=limits.max_run_tokens,
            pending_confirmation_minutes=deps.settings.runtime_pending_timeout_minutes,
            pending_max_minutes=deps.settings.runtime_pending_timeout_max_minutes,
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
    """认领前就取消了的对话型运行（建出来就是 running）：一个节点都不跑。

    恢复前、暂停时也查：处理完待处理项到恢复认领之间、引擎存现场期间收到的取消。
    """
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
    if result.pause is not None:
        await _park(claimed, deps, publisher, (result, result.pause))
        return
    if await finish_run(deps.session_factory, claimed.id, _ending(result)):
        await publisher.publish(*_terminal_event(claimed.kind, result))
    else:
        logger.info("运行已在别处结束，不再写终态：%s", claimed.id)
    await publisher.expire()
    if not claimed.debug:
        await _report_missed(deps, result.missed)


def parking(result: RunResult, pause: PauseOutcome) -> RunParking:
    """暂停时写进运行的：用量、并进 run.state 的现场（变量池、图上的进度、暂停的现场），
    和最早的截止时间。"""
    state: dict[str, Any] = {POOL_STATE_KEY: result.pool, **pause.state_patch()}
    if result.progress is not None:
        state[GRAPH_STATE_KEY] = result.progress.to_state()
    return RunParking(usage=result.usage, state=state, deadline=pause.deadline)


def pending_event(item: PendingItem) -> RunEventName:
    if isinstance(item, ToolConfirmationItem):
        return RunEventName.TOOL_CONFIRM_REQUIRED
    return RunEventName.HUMAN_INPUT_REQUIRED


async def _park(
    claimed: ClaimedRun,
    deps: EngineDeps,
    publisher: EventPublisher,
    paused: tuple[RunResult, PauseOutcome],
) -> None:
    """存好现场再按顺序发待处理项：客户端看到的待处理项都已经落库。"""
    result, pause = paused
    if not await pause_run(deps.session_factory, claimed.id, parking(result, pause)):
        logger.info("运行已在别处结束，不再暂停：%s", claimed.id)
        await publisher.expire()
        return
    if await _cancel_requested(deps, claimed.id):
        # 存现场期间收到的取消：那时运行还是 running，没被直接取消，这里补上
        await cancel_run(claimed.id, deps)
        return
    for item in pause.pending:
        await publisher.publish(pending_event(item), item)


async def _fail(
    launch: Launch, deps: EngineDeps, publisher: EventPublisher, error: NodeError
) -> RunResult:
    """还没开始调度就失败：开始时没有步骤，用量为零；恢复时用量、变量池照旧，
    暂停中的步骤一并标 failed。"""
    claimed = launch.run
    result = RunResult(status=RunStatus.FAILED, usage={}, elapsed_ms=0, pool={}, error=error)
    try:
        if launch.resumed:
            written = await fail_open_run(deps.session_factory, claimed.id, error)
        else:
            written = await finish_run(deps.session_factory, claimed.id, _ending(result))
    except Exception:
        logger.exception("写运行失败状态出错：%s", claimed.id)
        return result
    if written:
        await publisher.publish(*_terminal_event(claimed.kind, result))
    await publisher.expire()
    await release_ended(claimed.id, deps)
    return result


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
    await release_ended(claimed.id, deps)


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
