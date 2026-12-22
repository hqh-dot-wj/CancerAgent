"""一次运行在内存里的执行（docs/design/agent-v1.md 第 14.2–14.7、14.10、16 节）。

跑节点、写变量池、记步骤、发事件；调度交给 Scheduler，暂停与恢复的账交给 PauseBook（pausing.py）。
这里不碰数据库：步骤交给 StepSink，事件交给 EventPublisher，单元测试换成内存里的替身就能跑整张图。

- 执行器抛出未处理的异常：节点失败、运行失败，错误码 INTERNAL_ERROR，堆栈进日志，
  事件和库里只写通用说明；NodeExecutionError 按它带的错误码失败；RunCancelledError 按取消处理。
- 节点成功后输出一次性写进变量池，写入前按输出声明检查类型，不符就让节点失败（OUTPUT_INVALID）。
- 被取消的步骤标为 cancelled，不发 node.end（事件的 status 没有 cancelled，客户端看 run.end）。
- 智能体、大模型节点有回复节点转发它的 text 时，开始时给它一个分接口；输出写进变量池后再关上，
  回复节点随后渲染 S.text 之后的那段模板。
- 按存下的进度接着跑（RunSpec.resume）：已有结论的回复节点开始前就记为结束，后面的回复节点不等它；
  结束时把图上的进度交给调用方（RunResult.progress），存进 run.state.graph。
- 暂停（第 14.7 节）：节点返回 paused，步骤改为 paused，发 node.end(status=paused)，
  调度不再启动新节点；这一段以 paused 结束时，RunResult.pause 是要存进 run.state 的现场。
  恢复（RunSpec.carried）时暂停中的节点沿用原来的步骤、重发 node.start，交给执行器的 resume；
  运行超时、执行次数、token 接着上一段算。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from app.agent.dsl import NS_CONV, NodeType
from app.agent.enums import AgentKind
from app.core.utils.ids import uuid7
from app.runtime.engine.context import (
    NodeError,
    NodeExecutionError,
    NodeOutcome,
    NodeStatus,
    PlannedNode,
    RunCancelledError,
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
from app.runtime.engine.node_context import EngineNodeContext, PendingPolicy, RunBudget, RunScope
from app.runtime.engine.pause_state import HeldNode, PauseOutcome
from app.runtime.engine.pausing import PauseBook, accept_pause
from app.runtime.engine.publisher import outputs_preview
from app.runtime.engine.scheduler import INTERNAL_MESSAGE, NodeResult, Scheduler, Stop
from app.runtime.engine.spec import (
    ExecutionLimits,
    ExecutorLookup,
    RunResult,
    RunServices,
    RunSpec,
)
from app.runtime.engine.steps import StepRecord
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

MS_PER_SECOND = 1000
END_NOT_REACHED_MESSAGE = "运行结束时，结束节点没有执行"
_STEP_STATUS: Mapping[NodeStatus, StepStatus] = {
    "succeeded": StepStatus.SUCCEEDED,
    "failed": StepStatus.FAILED,
    "paused": StepStatus.PAUSED,
}


class RunExecution:
    """实现调度器的 NodeRunner。cancel、interrupt 由后台巡视在运行期间调用。"""

    def __init__(self, spec: RunSpec, services: RunServices) -> None:
        self._spec = spec
        self._plan = spec.plan
        self._pool = spec.pool
        self._services = services
        self._clock = services.clock
        self._started = services.clock()
        self._book = PauseBook(spec.run_id, spec.carried, services.steps, services.now)
        deadline = self._started + self._book.time_left(spec.limits.timeout_seconds)
        self._budget = RunBudget(spec.limits.max_run_tokens, deadline, services.clock)
        self._sequencer = AnswerSequencer(spec.plan.answers, self._publish_delta)
        self._book.restore(self._budget, self._sequencer)
        self._scope = RunScope(
            meta=spec.meta,
            pool=spec.pool,
            budget=self._budget,
            history=spec.history,
            publisher=services.publisher,
            sequencer=self._sequencer,
            model_hub=services.model_hub,
            retrieval=services.retrieval,
            toolhub=services.toolhub,
            pending=PendingPolicy(
                now=services.now,
                confirmation_minutes=spec.limits.pending_confirmation_minutes,
                max_minutes=spec.limits.pending_max_minutes,
            ),
            conversation_types={var.name: var.type for var in spec.plan.conversation},
        )
        self._sources = spec.plan.stream_sources()
        # 恢复的来源节点先备好分接口：随它停下的回复节点恢复时要接着读
        self._taps: dict[str, TextTap] = {
            node_id: TextTap() for node_id in self._book.resumed_ids if node_id in self._sources
        }
        self._scheduler = Scheduler(
            spec.plan,
            self,
            max_parallel=spec.limits.max_parallel,
            max_executions=spec.limits.max_node_executions,
            deadline=deadline,
            clock=services.clock,
            resume=spec.resume,
            executions=self._book.executions,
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

    async def resume_node(self, node_id: str) -> NodeResult:
        planned = self._plan.nodes[node_id]
        held = self._book.resumed(node_id)
        step = self._book.reopen(planned, held, self._step_input(node_id))
        try:
            return await self._run_step(planned, step, held.stream_source, held)
        except asyncio.CancelledError:
            self._abandon(planned, step)
            raise

    async def _run_step(
        self,
        planned: PlannedNode,
        step: StepRecord,
        stream_source: str | None,
        held: HeldNode | None = None,
    ) -> NodeResult:
        ctx = self._context(planned, step, stream_source)
        start = NodeStartData(
            node_id=planned.id, node_type=planned.type, step_id=str(step.id), attempt=step.attempt
        )
        await self._services.publisher.publish(RunEventName.NODE_START, start)
        started = self._clock()
        outcome = await self._invoke(planned, ctx, held)
        if outcome is None:
            return await self._halt(planned, step, stream_source)
        return await self._close(planned, step, ctx, (outcome, started))

    async def _halt(
        self, planned: PlannedNode, step: StepRecord, stream_source: str | None
    ) -> NodeResult:
        """执行器收到取消。转发的来源停下了（不是运行在取消）：回复节点随它一起停下。"""
        following = stream_source is not None and self._book.follows_paused(stream_source)
        if stream_source is None or not following or self._budget.cancelled:
            self._abandon(planned, step)
            return NodeResult(planned.id, "cancelled")
        relayed = self._sequencer.emitted(planned.id)
        end = self._book.hold_follower(planned, step, stream_source, relayed)
        await self._services.publisher.publish(RunEventName.NODE_END, end)
        return NodeResult(planned.id, "paused")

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
            # 随来源停下又恢复的回复节点：S 之前的一段和 S 停下前的文本都已经推过了
            prefix = "" if self._book.relayed(planned.id) is not None else split.prefix
            stream = AnswerStream(stream_source, prefix, split.suffix, tap)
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
        outcome = self._book.with_relayed(planned.id, timing[0])
        self._settle_tap(planned.id, outcome.status)
        usage = self._book.step_usage(planned.id, outcome.usage, ctx.charged)
        self._end_step(step, ctx, outcome, usage)
        if outcome.status == "paused":
            # 发 node.end 之前记下：随它停下的回复节点醒来时据此判断
            self._book.hold(planned, step, (outcome, usage))
        elapsed_ms = int((self._clock() - timing[1]) * MS_PER_SECOND)
        await self._services.publisher.publish(
            RunEventName.NODE_END, _end_event(planned, step, outcome, (usage, elapsed_ms))
        )
        if outcome.status == "failed":
            return NodeResult(planned.id, "failed", error=outcome.error)
        if outcome.status == "paused":
            return NodeResult(planned.id, "paused")
        if planned.type == NodeType.ANSWER:
            await self._sequencer.finish(planned.id)
        return NodeResult(planned.id, "succeeded", handles=outcome.handles)

    def _settle_tap(self, node_id: str, status: NodeStatus) -> None:
        """成功时关上，转发它的回复节点随后渲染剩下的模板；暂停时以失败关上，回复节点随它停下。

        失败时不关：转发它的回复节点接着等，由调度随运行一起取消，错误只记在这个节点上。
        """
        tap = self._taps.get(node_id)
        if tap is not None and status != "failed":
            tap.close(ok=status == "succeeded")

    def _end_step(
        self, step: StepRecord, ctx: EngineNodeContext, outcome: NodeOutcome, usage: StepUsage
    ) -> None:
        succeeded = outcome.status == "succeeded"
        step.status = _STEP_STATUS[outcome.status]
        # 暂停的步骤还没结束：恢复后接着用，真正结束时再写结束时间
        step.ended_at = None if outcome.status == "paused" else self._services.now()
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

    async def _invoke(
        self, planned: PlannedNode, ctx: EngineNodeContext, held: HeldNode | None
    ) -> NodeOutcome | None:
        """跑执行器，把各种失败都换成 failed 的结果；收到取消时返回 None。

        held 是恢复的节点：交给 resume；随来源停下的回复节点没有待处理项，照常 run，接着转发。
        失败时不带用量，_close 按这个步骤计过的（含暂停前的）算。
        """
        try:
            executor = self._services.executors(planned.type)
            if held is None or held.stream_source is not None:
                outcome = await executor.run(planned, ctx)
            else:
                outcome = await executor.resume(planned, ctx, self._book.resume_input(held))
        except RunCancelledError:
            return None
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message)
        except Exception:
            logger.exception("节点执行出错：run=%s node=%s", self._spec.run_id, planned.id)
            return failed(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE)
        return self._accept(planned, outcome)

    def _accept(self, planned: PlannedNode, outcome: NodeOutcome) -> NodeOutcome:
        if outcome.status == "paused":
            return accept_pause(planned, outcome)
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

    def _settle_pause(self, status: RunStatus) -> PauseOutcome | None:
        """以暂停结束：交出要存的现场；以别的原因结束：停下的步骤改为 cancelled。"""
        if status != RunStatus.PAUSED:
            self._book.release()
            return None
        return self._book.outcome(
            ready=self._scheduler.waiting,
            remaining_ms=int(self._budget.remaining() * MS_PER_SECOND),
            answers=self._sequencer.snapshot(),
            missed=self._budget.missed,
        )

    def _result(self, stop: Stop | None) -> RunResult:
        verdict = self._verdict(stop)
        succeeded = verdict.status == RunStatus.SUCCEEDED
        chat = self._plan.kind == AgentKind.CHAT
        # 活动时间接着上一段算，不含暂停
        segment_ms = int((self._clock() - self._started) * MS_PER_SECOND)
        elapsed_ms = self._book.active_ms + segment_ms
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
            pause=self._settle_pause(verdict.status),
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
        status=outcome.status,
        elapsed_ms=elapsed_ms,
        tokens=TokenCount(input=usage.input_tokens, output=usage.output_tokens),
        output_preview=outputs_preview(outcome.outputs) if succeeded else None,
        error=None if error is None else EventError(code=error.code.value, message=error.message),
    )
