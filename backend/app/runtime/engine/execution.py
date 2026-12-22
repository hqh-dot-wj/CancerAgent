"""一次运行在内存里的执行（docs/design/agent-v1.md 第 14.2–14.6、14.10、16 节）。

跑节点、写变量池、记步骤、发事件；调度交给 Scheduler。这里不碰数据库：步骤交给 StepSink，
事件交给 EventPublisher，单元测试换成内存里的替身就能跑整张图。

- 执行器抛出未处理的异常：节点失败、运行失败，错误码 INTERNAL_ERROR，堆栈进日志，
  事件和库里只写通用说明；NodeExecutionError 按它带的错误码失败；RunCancelledError 按取消处理。
- 节点成功后输出一次性写进变量池，写入前按输出声明检查类型，不符就让节点失败（OUTPUT_INVALID）。
- 被取消的步骤标为 cancelled，不发 node.end（事件的 status 没有 cancelled，客户端看 run.end）。
- 智能体、大模型节点有回复节点转发它的 text 时，开始时给它一个分接口；输出写进变量池后再关上，
  回复节点随后渲染 S.text 之后的那段模板。
- 按存下的进度接着跑（RunSpec.resume）：已有结论的回复节点开始前就记为结束，后面的回复节点不等它；
  结束时把图上的进度交给调用方（RunResult.progress），存进 run.state.graph。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from app.agent.dsl import NS_CONV, NodeType
from app.agent.enums import AgentKind
from app.core.utils.ids import uuid7
from app.runtime.engine.context import (
    HistoryTurn,
    NodeError,
    NodeExecutionError,
    NodeExecutor,
    NodeOutcome,
    PlannedNode,
    RunCancelledError,
    RunMeta,
    RuntimeModelHub,
    RuntimeRetrieval,
    StepUsage,
    failed,
)
from app.runtime.engine.events import (
    DeltaData,
    EventError,
    NodeEndData,
    NodeStartData,
    RunEventName,
    TokenCount,
)
from app.runtime.engine.node_context import (
    EngineNodeContext,
    MissedQuery,
    RunBudget,
    RunScope,
)
from app.runtime.engine.plan import ExecutionPlan
from app.runtime.engine.pool import VariablePool
from app.runtime.engine.progress import GraphProgress, Resume
from app.runtime.engine.publisher import EventPublisher, outputs_preview
from app.runtime.engine.scheduler import INTERNAL_MESSAGE, NodeResult, Scheduler, Stop
from app.runtime.engine.steps import StepRecord, StepSink
from app.runtime.engine.streaming import AnswerSequencer, AnswerStream, TextTap
from app.runtime.enums import RunErrorCode, RunStatus, StepStatus

__all__ = [
    "ExecutionLimits",
    "ExecutorLookup",
    "RunExecution",
    "RunResult",
    "RunServices",
    "RunSpec",
]

logger = logging.getLogger("app.runtime.engine")

ExecutorLookup = Callable[[NodeType], NodeExecutor]
MS_PER_SECOND = 1000
PAUSE_UNSUPPORTED = "暂停要到 M2.3 才支持"
END_NOT_REACHED_MESSAGE = "运行结束时，结束节点没有执行"


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


@dataclass(frozen=True, slots=True)
class ExecutionLimits:
    """整次运行的上限（第 14.10 节）：快照里合并好的 limits，加上平台的并发数。"""

    max_parallel: int
    max_node_executions: int
    timeout_seconds: float
    max_run_tokens: int


@dataclass(frozen=True, slots=True)
class RunSpec:
    run_id: uuid.UUID
    meta: RunMeta
    plan: ExecutionPlan
    pool: VariablePool
    history: tuple[HistoryTurn, ...]
    limits: ExecutionLimits
    # 按存下的进度接着调度（从这里往下跑）；None 是从开始节点跑起
    resume: Resume | None = None


@dataclass(frozen=True, slots=True)
class RunServices:
    publisher: EventPublisher
    steps: StepSink
    model_hub: RuntimeModelHub
    retrieval: RuntimeRetrieval
    executors: ExecutorLookup
    clock: Callable[[], float] = time.monotonic
    now: Callable[[], datetime] = _utcnow


@dataclass(frozen=True, slots=True)
class RunResult:
    """调度结束后要写回运行、发终态事件的东西。"""

    status: RunStatus
    usage: dict[str, Any]
    elapsed_ms: int
    pool: dict[str, dict[str, Any]]
    answer: str | None = None
    outputs: dict[str, Any] | None = None
    error: NodeError | None = None
    error_node_id: str | None = None
    # 成功的对话型运行写回的会话变量；失败不写回（第 3.2 节变量赋值）
    conversation: dict[str, Any] | None = None
    missed: tuple[MissedQuery, ...] = ()
    # 图上的进度；还没开始调度就失败时为 None
    progress: GraphProgress | None = None


class RunExecution:
    """实现调度器的 NodeRunner。cancel、interrupt 由后台巡视在运行期间调用。"""

    def __init__(self, spec: RunSpec, services: RunServices) -> None:
        self._spec = spec
        self._plan = spec.plan
        self._pool = spec.pool
        self._services = services
        self._clock = services.clock
        self._started = services.clock()
        deadline = self._started + spec.limits.timeout_seconds
        self._budget = RunBudget(spec.limits.max_run_tokens, deadline, services.clock)
        self._sequencer = AnswerSequencer(spec.plan.answers, self._publish_delta)
        self._scope = RunScope(
            meta=spec.meta,
            pool=spec.pool,
            budget=self._budget,
            history=spec.history,
            publisher=services.publisher,
            sequencer=self._sequencer,
            model_hub=services.model_hub,
            retrieval=services.retrieval,
            conversation_types={var.name: var.type for var in spec.plan.conversation},
        )
        self._sources = spec.plan.stream_sources()
        self._taps: dict[str, TextTap] = {}
        self._scheduler = Scheduler(
            spec.plan,
            self,
            max_parallel=spec.limits.max_parallel,
            max_executions=spec.limits.max_node_executions,
            deadline=deadline,
            clock=services.clock,
            resume=spec.resume,
        )

    def cancel(self) -> None:
        """收到取消标记：执行器下次 check_cancelled 时抛出，正在跑的节点任务被取消。"""
        self._budget.cancelled = True
        self._scheduler.stop(Stop(RunStatus.CANCELLED))

    def interrupt(self, error: NodeError) -> None:
        """心跳写不进去了（运行已被巡检标为中断）：停下来，结束时的条件 UPDATE 不会成功。"""
        self._budget.cancelled = True
        self._scheduler.stop(Stop(RunStatus.FAILED, error))

    async def execute(self) -> RunResult:
        await self._settle_resumed_answers()
        stop = await self._scheduler.run()
        for tap in self._taps.values():
            tap.close(ok=False)
        return self._result(stop)

    async def _settle_resumed_answers(self) -> None:
        """沿用的回复节点这次不执行，开始前就记为结束：排在后面的回复节点不用等它。"""
        resume = self._spec.resume
        if resume is None:
            return
        settled = resume.progress.settled
        for answer_id in self._plan.answers:
            if answer_id in settled:
                await self._sequencer.finish(answer_id)

    # ---------------------------------------------------------------- NodeRunner

    async def run_node(self, node_id: str, stream_source: str | None) -> NodeResult:
        planned = self._plan.nodes[node_id]
        step = self._open_step(planned)
        try:
            return await self._run_step(planned, step, stream_source)
        except asyncio.CancelledError:
            # 停在哪一处等待都要给步骤收尾，库里不留 running 的步骤
            self._abandon(planned, step)
            raise

    async def _run_step(
        self, planned: PlannedNode, step: StepRecord, stream_source: str | None
    ) -> NodeResult:
        ctx = self._context(planned, step, stream_source)
        start = NodeStartData(
            node_id=planned.id, node_type=planned.type, step_id=str(step.id), attempt=step.attempt
        )
        await self._services.publisher.publish(RunEventName.NODE_START, start)
        started = self._clock()
        outcome = await self._invoke(planned, ctx)
        if outcome is None:
            self._abandon(planned, step)
            return NodeResult(planned.id, "cancelled")
        return await self._close(planned, step, ctx, (outcome, started))

    async def skip_node(self, node_id: str) -> None:
        planned = self._plan.nodes[node_id]
        self._pool.write_skipped(node_id, planned.outputs)
        now = self._services.now()
        step = self._record(planned, StepStatus.SKIPPED, started_at=now)
        step.ended_at = now
        self._services.steps.put(step)
        end = NodeEndData(node_id=node_id, step_id=str(step.id), status="skipped")
        await self._services.publisher.publish(RunEventName.NODE_END, end)
        if planned.type == NodeType.ANSWER:
            await self._sequencer.finish(node_id)

    # ---------------------------------------------------------------- 步骤

    def _record(
        self, planned: PlannedNode, status: StepStatus, *, started_at: datetime
    ) -> StepRecord:
        return StepRecord(
            id=uuid7(),
            run_id=self._spec.run_id,
            node_id=planned.id,
            node_type=planned.type.value,
            status=status,
            started_at=started_at,
        )

    def _step_input(self, node_id: str) -> dict[str, Any] | None:
        """节点用到的变量此刻的值，键是「命名空间.名字」。"""
        refs = self._plan.inputs.get(node_id, ())
        if not refs:
            return None
        return {f"{namespace}.{name}": self._pool.get(namespace, name) for namespace, name in refs}

    def _open_step(self, planned: PlannedNode) -> StepRecord:
        step = self._record(planned, StepStatus.RUNNING, started_at=self._services.now())
        step.input = self._step_input(planned.id)
        self._services.steps.put(step)
        if planned.id in self._sources:
            self._taps[planned.id] = TextTap()
        return step

    def _context(
        self, planned: PlannedNode, step: StepRecord, stream_source: str | None
    ) -> EngineNodeContext:
        stream = None
        if stream_source is not None:
            split = self._plan.streams[planned.id][stream_source]
            tap = self._taps[stream_source]
            stream = AnswerStream(stream_source, split.prefix, split.suffix, tap)
        return EngineNodeContext(
            self._scope,
            planned,
            step_id=str(step.id),
            tap=self._taps.get(planned.id),
            stream=stream,
        )

    def _abandon(self, planned: PlannedNode, step: StepRecord) -> None:
        """节点被取消：步骤标为 cancelled，分接口关掉，提前开始的回复节点不再等它。

        已经记了结果的步骤（发 node.end 时被取消）不改。
        """
        tap = self._taps.get(planned.id)
        if tap is not None:
            tap.close(ok=False)
        if step.status is not StepStatus.RUNNING:
            return
        step.status = StepStatus.CANCELLED
        step.ended_at = self._services.now()
        self._services.steps.put(step)

    async def _close(
        self,
        planned: PlannedNode,
        step: StepRecord,
        ctx: EngineNodeContext,
        timing: tuple[NodeOutcome, float],
    ) -> NodeResult:
        outcome, started = timing
        succeeded = outcome.status == "succeeded"
        tap = self._taps.get(planned.id)
        # 失败时不关：转发它的回复节点接着等，由调度随运行一起取消，错误只记在这个节点上
        if tap is not None and succeeded:
            tap.close(ok=True)
        usage = outcome.usage or ctx.charged
        self._end_step(step, ctx, outcome, usage)
        elapsed_ms = int((self._clock() - started) * MS_PER_SECOND)
        await self._services.publisher.publish(
            RunEventName.NODE_END, _end_event(planned, step, outcome, (usage, elapsed_ms))
        )
        if not succeeded:
            return NodeResult(planned.id, "failed", error=outcome.error)
        if planned.type == NodeType.ANSWER:
            await self._sequencer.finish(planned.id)
        return NodeResult(planned.id, "succeeded", handles=outcome.handles)

    def _end_step(
        self, step: StepRecord, ctx: EngineNodeContext, outcome: NodeOutcome, usage: StepUsage
    ) -> None:
        succeeded = outcome.status == "succeeded"
        step.status = StepStatus.SUCCEEDED if succeeded else StepStatus.FAILED
        step.ended_at = self._services.now()
        step.input = self._step_input(step.node_id)
        step.output = dict(outcome.outputs) if succeeded and outcome.outputs else None
        detail = dict(outcome.detail or {})
        if ctx.warnings:
            detail["warnings"] = list(ctx.warnings)
        step.detail = detail or None
        # 没调模型的节点不记用量，库里是 NULL
        step.usage = None if usage == StepUsage() else usage
        if outcome.error is not None:
            step.error_code = outcome.error.code.value
            step.error_message = outcome.error.message
        self._services.steps.put(step)

    # ---------------------------------------------------------------- 执行器

    async def _invoke(self, planned: PlannedNode, ctx: EngineNodeContext) -> NodeOutcome | None:
        """跑执行器，把各种失败都换成 failed 的结果；收到取消时返回 None。"""
        try:
            executor = self._services.executors(planned.type)
            outcome = await executor.run(planned, ctx)
        except RunCancelledError:
            return None
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message, usage=ctx.charged)
        except Exception:
            logger.exception("节点执行出错：run=%s node=%s", self._spec.run_id, planned.id)
            return failed(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE, usage=ctx.charged)
        return self._accept(planned, outcome)

    def _accept(self, planned: PlannedNode, outcome: NodeOutcome) -> NodeOutcome:
        if outcome.status == "paused":
            logger.error("节点要求暂停，M2.1 不支持：run=%s node=%s", self._spec.run_id, planned.id)
            return failed(RunErrorCode.INTERNAL_ERROR, PAUSE_UNSUPPORTED, usage=outcome.usage)
        if outcome.status == "failed":
            if outcome.error is not None:
                return outcome
            return failed(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE, usage=outcome.usage)
        unknown = sorted(set(outcome.handles) - set(planned.handles))
        if unknown:
            logger.error("节点给出了不存在的出口 %s：node=%s", unknown, planned.id)
            return failed(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE, usage=outcome.usage)
        try:
            written = self._pool.write_outputs(planned.id, outcome.outputs, planned.outputs)
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message, usage=outcome.usage, detail=outcome.detail)
        return replace(outcome, outputs=written)

    async def _publish_delta(self, node_id: str, text: str) -> None:
        delta = DeltaData(node_id=node_id, text=text)
        await self._services.publisher.publish(RunEventName.DELTA, delta)

    # ---------------------------------------------------------------- 结果

    def _verdict(self, stop: Stop | None) -> Stop:
        if stop is not None:
            return stop
        task = self._plan.kind == AgentKind.TASK
        if task and not self._plan.partial and not self._scheduler.reached(self._plan.end_id):
            error = NodeError(RunErrorCode.END_NOT_REACHED, END_NOT_REACHED_MESSAGE)
            return Stop(RunStatus.FAILED, error)
        return Stop(RunStatus.SUCCEEDED)

    def _answer(self) -> str | None:
        """对话型的回答；单节点试跑只在试的是回复节点时有。"""
        if self._plan.kind != AgentKind.CHAT or (self._plan.partial and not self._plan.answers):
            return None
        return self._sequencer.answer()

    def _end_outputs(self) -> dict[str, Any] | None:
        end_id = self._plan.end_id
        if end_id is None:
            return None
        return {
            decl.name: self._pool.get(end_id, decl.name)
            for decl in self._plan.nodes[end_id].outputs
        }

    def _usage(self, elapsed_ms: int) -> dict[str, Any]:
        used = self._budget.used
        return {
            "input_tokens": used.input_tokens,
            "output_tokens": used.output_tokens,
            "cost_cny": used.cost_cny,
            "node_executions": self._scheduler.executions,
            "active_ms": elapsed_ms,
        }

    def _result(self, stop: Stop | None) -> RunResult:
        verdict = self._verdict(stop)
        succeeded = verdict.status == RunStatus.SUCCEEDED
        chat = self._plan.kind == AgentKind.CHAT
        elapsed_ms = int((self._clock() - self._started) * MS_PER_SECOND)
        return RunResult(
            status=verdict.status,
            usage=self._usage(elapsed_ms),
            elapsed_ms=elapsed_ms,
            pool=self._pool.to_state(),
            answer=self._answer(),
            outputs=self._end_outputs() if succeeded and not chat else None,
            error=verdict.error,
            error_node_id=verdict.node_id,
            conversation=self._pool.namespace(NS_CONV) if succeeded and chat else None,
            missed=tuple(self._budget.missed),
            progress=self._scheduler.progress(),
        )


def _end_event(
    planned: PlannedNode,
    step: StepRecord,
    outcome: NodeOutcome,
    measured: tuple[StepUsage, int],
) -> NodeEndData:
    usage, elapsed_ms = measured
    succeeded = outcome.status == "succeeded"
    error = outcome.error
    return NodeEndData(
        node_id=planned.id,
        step_id=str(step.id),
        status="succeeded" if succeeded else "failed",
        elapsed_ms=elapsed_ms,
        tokens=TokenCount(input=usage.input_tokens, output=usage.output_tokens),
        output_preview=outputs_preview(outcome.outputs) if succeeded else None,
        error=None if error is None else EventError(code=error.code.value, message=error.message),
    )
