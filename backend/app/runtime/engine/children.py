"""子运行（docs/design/agent-v1.md 第 28.5 节）：子流程节点和智能体工具共用，ChildRuns 的实现。

一次调用：

1. 按调用点从 RunMeta.subflows 取锁定的版本，从 RunMeta.targets 取它的输入输出；取不到、或者调用链
   超过 2 层（发布校验已经挡住，这是兜底），按 SUBFLOW_FAILED 失败，不建子运行；
2. 取目标版本的快照，输入按它开始节点的声明校验（同正式运行，runtime/inputs.py），不通过同样按
   SUBFLOW_FAILED 失败；
3. 新建一行 run：parent_run_id 是当前运行，agent_version_id 是锁定的版本，kind 取目标的；debug、
   发起人同父运行；没有会话（conversation_id、debug_session_id 为 null），会话变量用默认值、不写回。
   调试的子运行把快照另存进 state.snapshot：调试运行的快照都从那里读（准备、变量面板）。
   建出来就是 running、带心跳，没有引擎标记，同对话型由认领写上；进程在认领前没了，巡检按心跳处理；
4. 在当前进程里跑完，走 launcher 同一条路：认领、准备（含第 13.4 节的复查）、执行、收尾，事件发到
   子运行自己的流。和顶层运行不同的是：计量用途同父运行、深度加 1（prepare.Lineage）；截止时间取
   子运行自己的超时和父运行剩余时间中较早的一个；执行器要暂停时按 PAUSE_UNSUPPORTED 失败
   （no_pause），再按节点的错误策略处理；
5. 结果交回调用方：任务型是结束节点的输出，对话型是 {"text": 回答}，带上子运行的用量，
   由执行器计入父步骤和父运行（ctx.charge_tokens）。

子运行在单独的任务里跑，调用方等它的结果。父节点被取消时（取消运行、运行超时、迭代的别的轮失败、
进程退出），子运行按取消结束：标为 cancelled、发 run.end，等它收完尾再把取消接着往上抛。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import service as agent_service
from app.agent.dsl import SUBFLOW_TEXT_OUTPUT, NodeType, Snapshot
from app.agent.enums import AgentKind
from app.agent.service import AgentIo
from app.core.errors import AppError
from app.core.utils.ids import uuid7
from app.runtime.engine.context import (
    AgentCall,
    AgentCallResult,
    NodeContext,
    NodeError,
    NodeExecutionError,
    NodeExecutor,
    NodeOutcome,
    PlannedNode,
    ResumeInput,
    RunMeta,
    StepUsage,
    failed,
)
from app.runtime.engine.prepare import Lineage
from app.runtime.engine.runs import SNAPSHOT_STATE_KEY, ClaimedRun, claim_run
from app.runtime.engine.spec import ExecutorLookup, RunResult
from app.runtime.enums import RunErrorCode, RunStatus
from app.runtime.inputs import validate_start_inputs
from app.runtime.tables import RunTable

if TYPE_CHECKING:
    from app.runtime.engine import EngineDeps

__all__ = [
    "MAX_CALL_DEPTH",
    "PAUSE_UNSUPPORTED_MESSAGE",
    "ChildControl",
    "ChildStarter",
    "EngineChildRuns",
    "no_pause",
]

# 调用链最多几层（第 28.4 节）：顶层为 0，每调一层加 1
MAX_CALL_DEPTH = 2
PAUSE_UNSUPPORTED_MESSAGE = "子运行里的节点不能暂停"
TARGET_GONE_MESSAGE = "子流程的目标智能体或这个版本已经不存在"
UNFINISHED_MESSAGE = "子运行没有正常结束"

CallStatus = Literal["succeeded", "failed", "cancelled"]

# 跑着的子运行：任务要有强引用；父节点被取消以后还要等它收尾
_CHILD_TASKS: set[asyncio.Task[AgentCallResult]] = set()


class _Cancellable(Protocol):
    def cancel(self) -> None: ...


@dataclass(eq=False, slots=True)
class ChildControl:
    """launcher 跑子运行时用：调用关系、截止时刻，和父节点被取消时的开关。"""

    lineage: Lineage
    deadline: float  # time.monotonic() 的截止时刻：父运行剩下的时间
    clock: Callable[[], float] = time.monotonic
    cancelled: bool = False
    _execution: _Cancellable | None = field(default=None, init=False, repr=False)

    def timeout(self, own: float) -> float:
        """子运行的超时：它自己的和父运行剩下的取小。"""
        return min(own, max(0.0, self.deadline - self.clock()))

    def attach(self, execution: _Cancellable) -> None:
        """开始调度前接上；父节点已经被取消的，马上取消，一个节点都不跑。"""
        self._execution = execution
        if self.cancelled:
            execution.cancel()

    def cancel(self) -> None:
        self.cancelled = True
        if self._execution is not None:
            self._execution.cancel()


# launcher 跑一段子运行的入口：准备、执行、收尾，返回结果（launcher 导入本模块，由它传进来）
type ChildStarter = Callable[[ClaimedRun, EngineDeps, ChildControl], Awaitable[RunResult]]


class EngineChildRuns:
    """ChildRuns 的实现：每次运行一个，子运行里再调子运行也用它。"""

    def __init__(self, deps: EngineDeps, start: ChildStarter) -> None:
        self._deps = deps
        self._start = start

    async def call(
        self, parent: RunMeta, call: AgentCall, *, remaining_seconds: float
    ) -> AgentCallResult:
        target = _target_of(parent, call.call_site)
        lineage = Lineage(parent.run_id, parent.call_depth + 1, parent.purpose)
        control = ChildControl(lineage, deadline=time.monotonic() + max(0.0, remaining_seconds))
        task = asyncio.create_task(self._run(parent, target, call, control))
        _CHILD_TASKS.add(task)
        task.add_done_callback(_CHILD_TASKS.discard)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            control.cancel()
            await _settled(task)
            raise

    async def _run(
        self, parent: RunMeta, target: AgentIo, call: AgentCall, control: ChildControl
    ) -> AgentCallResult:
        child_id = await self._create(parent, target, call)
        claimed = await claim_run(self._deps.session_factory, child_id)
        if claimed is None:
            raise NodeExecutionError(RunErrorCode.INTERNAL_ERROR, "新建的子运行认领不到")
        result = await self._start(claimed, self._deps, control)
        return _call_result(child_id, claimed.kind, result)

    async def _create(self, parent: RunMeta, target: AgentIo, call: AgentCall) -> uuid.UUID:
        """取目标版本的快照，按它校验输入，再建行；提交以后才认领。"""
        async with self._deps.session_factory() as session:
            snapshot = await _snapshot_of(session, target)
            inputs = _inputs_of(snapshot, call.inputs)
            row = _child_row(parent, target, snapshot, inputs)
            session.add(row)
            await session.commit()
        return row.id


async def _settled(task: asyncio.Task[AgentCallResult]) -> None:
    """等子运行收完尾。它的结果、异常这时已经没人要了，取出来免得事件循环告警。"""
    await asyncio.wait({task})
    if not task.cancelled():
        task.exception()


def _subflow_failed(message: str) -> NodeExecutionError:
    return NodeExecutionError(RunErrorCode.SUBFLOW_FAILED, message)


def _target_of(parent: RunMeta, call_site: str) -> AgentIo:
    """调用点锁定的版本和它的输入输出。"""
    version_id = parent.subflows.get(call_site)
    if version_id is None:
        raise _subflow_failed(f"快照里没有调用点 {call_site} 锁定的版本")
    if parent.call_depth >= MAX_CALL_DEPTH:
        raise _subflow_failed(f"子流程的调用链超过 {MAX_CALL_DEPTH} 层")
    target = parent.targets.get(version_id)
    if target is None:
        raise _subflow_failed(TARGET_GONE_MESSAGE)
    return target


async def _snapshot_of(session: AsyncSession, target: AgentIo) -> Snapshot:
    try:
        compiled = await agent_service.load_published_snapshot(
            session, target.agent_id, version_id=target.version_id
        )
    except AppError as exc:
        raise _subflow_failed(TARGET_GONE_MESSAGE) from exc
    return compiled.snapshot


def _inputs_of(snapshot: Snapshot, given: Mapping[str, Any]) -> dict[str, Any]:
    """按目标开始节点的声明校验，返回要存进 run.inputs 的值（同正式运行）。"""
    try:
        return validate_start_inputs(snapshot, given)
    except AppError as exc:
        raise _subflow_failed(f"子运行的输入不符合要求：{exc.detail or exc.title}") from exc


def _child_row(
    parent: RunMeta, target: AgentIo, snapshot: Snapshot, inputs: dict[str, Any]
) -> RunTable:
    state = {SNAPSHOT_STATE_KEY: snapshot.model_dump(mode="json")} if parent.debug else {}
    return RunTable(
        id=uuid7(),
        agent_id=uuid.UUID(target.agent_id),
        agent_version_id=uuid.UUID(target.version_id),
        kind=snapshot.kind.value,
        debug=parent.debug,
        parent_run_id=uuid.UUID(parent.run_id),
        created_by=parent.principal.user_id,
        status=RunStatus.RUNNING.value,
        inputs=inputs,
        state=state,
        usage={},
        heartbeat_at=func.now(),
    )


def _usage_of(result: RunResult) -> StepUsage:
    usage = result.usage
    return StepUsage(
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cost_cny=float(usage.get("cost_cny") or 0.0),
    )


def _verdict(
    kind: AgentKind, result: RunResult
) -> tuple[CallStatus, dict[str, Any], NodeError | None]:
    if result.status == RunStatus.SUCCEEDED:
        if kind == AgentKind.CHAT:
            return "succeeded", {SUBFLOW_TEXT_OUTPUT: result.answer or ""}, None
        return "succeeded", dict(result.outputs or {}), None
    if result.status == RunStatus.CANCELLED:
        return "cancelled", {}, None
    error = result.error or NodeError(RunErrorCode.INTERNAL_ERROR, UNFINISHED_MESSAGE)
    return "failed", {}, error


def _call_result(run_id: uuid.UUID, kind: AgentKind, result: RunResult) -> AgentCallResult:
    status, outputs, error = _verdict(kind, result)
    return AgentCallResult(
        run_id=str(run_id),
        status=status,
        kind=kind,
        outputs=outputs,
        usage=_usage_of(result),
        error=error,
    )


# ---------------------------------------------------------------- 不能暂停


class _NoPause:
    """子运行里的执行器：要暂停时按 PAUSE_UNSUPPORTED 失败，用量和详情照带。"""

    def __init__(self, inner: NodeExecutor) -> None:
        self._inner = inner

    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        outcome = await self._inner.run(node, ctx)
        if outcome.status != "paused":
            return outcome
        return failed(
            RunErrorCode.PAUSE_UNSUPPORTED,
            PAUSE_UNSUPPORTED_MESSAGE,
            usage=outcome.usage,
            detail=outcome.detail,
        )

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resumed: ResumeInput
    ) -> NodeOutcome:
        # 子运行不会暂停，也就不会恢复；照旧交给原来的执行器，由它报错
        return await self._inner.resume(node, ctx, resumed)


def no_pause(lookup: ExecutorLookup) -> ExecutorLookup:
    """子运行的执行器表：每个执行器都包一层 _NoPause。"""

    def wrapped(node_type: NodeType) -> NodeExecutor:
        return _NoPause(lookup(node_type))

    return wrapped
