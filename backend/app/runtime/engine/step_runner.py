"""一步节点的执行（docs/design/agent-v1.md 第 14.4–14.7、28.5 节），主图和容器的一轮共用。

开步骤、调执行器、按错误策略重试和兜底（policy.py）、收尾、写变量池、发 node.start、node.end；
实现调度器的 NodeRunner。主图由 RunExecution（execution.py）装配，容器的一轮由 EngineBodyRuns
（body.py）装配。这里不碰数据库：步骤交给 StepSink，事件交给 EventPublisher。

- 执行器抛出未处理的异常：节点失败，错误码 INTERNAL_ERROR，堆栈进日志，事件和库里只写通用说明；
  NodeExecutionError 按它带的错误码失败；RunCancelledError 按取消处理。
- 节点成功后输出一次性写进变量池，写入前按输出声明检查类型，不符就让节点失败（OUTPUT_INVALID）。
- 输出和报错里的 NUL、孤立的代理字符（来自模型、工具、代码）在这里换成 U+FFFD：下游的参数、事件、
  步骤和运行的结果都从这里出去，带着它们写不进库（json_values.py）。
- 失败以后按错误策略：可重试的在同一个步骤里重试，attempt 加 1、再发一次 node.start，
  失败的那几次不发 node.end，步骤的用量是各次合计；重试也失败的按默认值或失败分支兜底，
  步骤和 node.end 记 failed、带上错误和写进池里的输出，对调度来说算成功结束，带上所选的出口。
- 被取消的步骤标为 cancelled，不发 node.end（事件的 status 没有 cancelled，客户端看 run.end）。
- 智能体、大模型、技能节点有回复节点转发它的 text 时，开始时给它一个分接口；输出写进变量池后再关上，
  回复节点随后渲染 S.text 之后的那段模板。按默认值兜底时，默认的 text 接着写进分接口。
- 容器的一轮（place 不为空）：步骤和事件带 parent_step_id、iteration_index、iteration_total，
  幂等键的节点路径是「容器 id/第几轮/节点 id」；节点不能暂停，要暂停按 PAUSE_UNSUPPORTED 失败，
  再按它的错误策略处理；步骤的用量记进 UsageTally，容器的步骤收尾时取走合计，只用来显示。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from app.agent.dsl import NodeType
from app.core.utils.ids import uuid7
from app.runtime.engine.context import (
    NodeExecutionError,
    NodeOutcome,
    NodeStatus,
    PlannedNode,
    RunCancelledError,
    StepUsage,
    failed,
)
from app.runtime.engine.events import (
    EventError,
    NodeEndData,
    NodeStartData,
    RunEventName,
    TokenCount,
)
from app.runtime.engine.node_context import EngineNodeContext, RunScope, add_usage
from app.runtime.engine.pause_state import HeldNode
from app.runtime.engine.pausing import PauseBook, accept_pause
from app.runtime.engine.plan import STREAM_OUTPUT, ExecutionPlan
from app.runtime.engine.policy import ERROR_HANDLING_KEY, fallback, retry_delay
from app.runtime.engine.publisher import outputs_preview
from app.runtime.engine.run_shared import RunShared, StepPlace
from app.runtime.engine.scheduler import INTERNAL_MESSAGE, NodeResult
from app.runtime.engine.steps import StepRecord
from app.runtime.engine.streaming import AnswerStream, TextTap
from app.runtime.enums import RunErrorCode, StepStatus
from app.runtime.json_values import storable, storable_json

__all__ = ["PAUSE_UNSUPPORTED_MESSAGE", "StepRunner"]

logger = logging.getLogger("app.runtime.engine")

MS_PER_SECOND = 1000
PAUSE_UNSUPPORTED_MESSAGE = "容器里的节点不能暂停"
_STEP_STATUS: Mapping[NodeStatus, StepStatus] = {
    "succeeded": StepStatus.SUCCEEDED,
    "failed": StepStatus.FAILED,
    "paused": StepStatus.PAUSED,
}


@dataclass(frozen=True, slots=True)
class _Attempt:
    """一个步骤最后一次尝试：执行器的结果、开始的时刻，和之前失败的几次用掉的。"""

    outcome: NodeOutcome
    started: float
    spent: StepUsage


def _storable(outcome: NodeOutcome) -> NodeOutcome:
    error = outcome.error
    if error is not None:
        error = replace(error, message=storable(error.message))
    return replace(outcome, outputs=storable_json(outcome.outputs), error=error)


class StepRunner:
    """调度器的 NodeRunner。book 是这一段的暂停账本；容器的一轮给一本空的，place 是它的位置。"""

    def __init__(
        self,
        plan: ExecutionPlan,
        scope: RunScope,
        shared: RunShared,
        *,
        book: PauseBook,
        place: StepPlace | None = None,
    ) -> None:
        self._plan = plan
        self._scope = scope
        self._pool = scope.pool
        self._shared = shared
        self._services = shared.services
        self._book = book
        self._place = place
        self._sources = plan.stream_sources()
        # 恢复的来源节点先备好分接口：随它停下的回复节点恢复时要接着读
        self._taps: dict[str, TextTap] = {
            node_id: TextTap() for node_id in book.resumed_ids if node_id in self._sources
        }

    def close_taps(self) -> None:
        """这一段结束：还开着的分接口以失败关上。"""
        for tap in self._taps.values():
            tap.close(ok=False)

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

    async def skip_node(self, node_id: str) -> None:
        planned = self._plan.nodes[node_id]
        self._pool.write_skipped(node_id, planned.outputs)
        now = self._services.now()
        step = self._record(planned, StepStatus.SKIPPED, started_at=now)
        step.ended_at = now
        self._services.steps.put(step)
        end = NodeEndData(
            node_id=node_id, step_id=str(step.id), status="skipped", **self._event_fields()
        )
        await self._services.publisher.publish(RunEventName.NODE_END, end)
        if planned.type == NodeType.ANSWER:
            await self._scope.sequencer.finish(node_id)

    async def _run_step(
        self,
        planned: PlannedNode,
        step: StepRecord,
        stream_source: str | None,
        held: HeldNode | None = None,
    ) -> NodeResult:
        """跑一个步骤；按错误策略重试时还是这个步骤，每次尝试一个新的 NodeContext。"""
        spent = StepUsage()
        while True:
            ctx = self._context(planned, step, stream_source)
            start = NodeStartData(
                node_id=planned.id,
                node_type=planned.type,
                step_id=str(step.id),
                attempt=step.attempt,
                **self._event_fields(),
            )
            await self._services.publisher.publish(RunEventName.NODE_START, start)
            started = self._services.clock()
            outcome = await self._invoke(planned, ctx, held)
            if outcome is None:
                return await self._halt(planned, step, stream_source)
            delay = self._retry_delay(planned, outcome, step.attempt, held)
            if delay is None:
                return await self._close(planned, step, ctx, _Attempt(outcome, started, spent))
            spent = add_usage(spent, self._book.step_usage(planned.id, outcome.usage, ctx.charged))
            await self._before_retry(planned, step, delay)

    def _retry_delay(
        self, planned: PlannedNode, outcome: NodeOutcome, attempt: int, held: HeldNode | None
    ) -> float | None:
        if outcome.status != "failed" or outcome.error is None:
            return None
        tap = self._taps.get(planned.id)
        return retry_delay(
            planned,
            outcome.error,
            attempt=attempt,
            paused=held is not None,
            delivered=tap is not None and tap.delivered,
        )

    async def _before_retry(self, planned: PlannedNode, step: StepRecord, delay: float) -> None:
        """重试前等 interval_ms，attempt 加 1。

        等待期间收到取消、到了截止时间，调度会取消这个任务，由 run_node 给步骤收尾。
        """
        self._unread_tap(planned.id)
        await asyncio.sleep(delay)
        step.attempt += 1
        self._services.steps.put(step)

    def _unread_tap(self, node_id: str) -> TextTap | None:
        """这个节点的分接口；还没交给回复节点时换一个新的，之前那次写的文本没人读过，不再推出去。"""
        tap = self._taps.get(node_id)
        if tap is None or tap.claimed:
            return tap
        fresh = self._taps[node_id] = TextTap()
        return fresh

    async def _halt(
        self, planned: PlannedNode, step: StepRecord, stream_source: str | None
    ) -> NodeResult:
        """执行器收到取消。转发的来源停下了（不是运行在取消）：回复节点随它一起停下。"""
        following = stream_source is not None and self._book.follows_paused(stream_source)
        if stream_source is None or not following or self._scope.budget.cancelled:
            self._abandon(planned, step)
            return NodeResult(planned.id, "cancelled")
        relayed = self._scope.sequencer.emitted(planned.id)
        end = self._book.hold_follower(planned, step, stream_source, relayed)
        await self._services.publisher.publish(RunEventName.NODE_END, end)
        return NodeResult(planned.id, "paused")

    # ---------------------------------------------------------------- 步骤

    def _event_fields(self) -> dict[str, Any]:
        return {} if self._place is None else self._place.event_fields()

    def _record(
        self, planned: PlannedNode, status: StepStatus, *, started_at: datetime
    ) -> StepRecord:
        place = self._place
        return StepRecord(
            id=uuid7(),
            run_id=self._shared.run_id,
            node_id=planned.id,
            node_type=planned.type.value,
            status=status,
            started_at=started_at,
            parent_step_id=None if place is None else place.parent_step_id,
            iteration_index=None if place is None else place.index,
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
            tap.claim()
            # 随来源停下又恢复的回复节点：S 之前的一段和 S 停下前的文本都已经推过了
            prefix = "" if self._book.relayed(planned.id) is not None else split.prefix
            stream = AnswerStream(stream_source, prefix, split.suffix, tap)
        place = self._place
        return EngineNodeContext(
            self._scope,
            planned,
            step_id=str(step.id),
            tap=self._taps.get(planned.id),
            stream=stream,
            attempt=step.attempt,
            node_path=None if place is None else place.node_path(planned.id),
        )

    def _abandon(self, planned: PlannedNode, step: StepRecord) -> None:
        """节点被取消：步骤标为 cancelled，分接口关掉，提前开始的回复节点不再等它。

        已经记了结果的步骤（发 node.end 时被取消）不改。
        """
        tap = self._taps.get(planned.id)
        if tap is not None:
            tap.close(ok=False)
        self._shared.tally.take(step.id)
        if step.status is not StepStatus.RUNNING:
            return
        step.status = StepStatus.CANCELLED
        step.ended_at = self._services.now()
        self._services.steps.put(step)

    async def _close(
        self, planned: PlannedNode, step: StepRecord, ctx: EngineNodeContext, last: _Attempt
    ) -> NodeResult:
        outcome = self._book.with_relayed(planned.id, last.outcome)
        outcome, rescued = self._rescue(planned, outcome)
        self._settle_tap(planned.id, outcome, rescued=rescued)
        usage = self._step_usage(planned, step, ctx, (outcome, last.spent))
        self._end_step(step, ctx, outcome, (usage, rescued))
        if outcome.status == "paused":
            # 发 node.end 之前记下：随它停下的回复节点醒来时据此判断
            self._book.hold(planned, step, (outcome, usage))
        elapsed_ms = int((self._services.clock() - last.started) * MS_PER_SECOND)
        end = self._end_event(step, outcome, (usage, elapsed_ms, rescued))
        await self._services.publisher.publish(RunEventName.NODE_END, end)
        if rescued:
            return NodeResult(planned.id, "succeeded", handles=outcome.handles)
        if outcome.status == "failed":
            return NodeResult(planned.id, "failed", error=outcome.error)
        if outcome.status == "paused":
            return NodeResult(planned.id, "paused")
        if planned.type == NodeType.ANSWER:
            await self._scope.sequencer.finish(planned.id)
        return NodeResult(planned.id, "succeeded", handles=outcome.handles)

    def _rescue(self, planned: PlannedNode, outcome: NodeOutcome) -> tuple[NodeOutcome, bool]:
        """重试也失败以后按错误策略兜底：默认值或失败分支的输出写进变量池，换成所选的出口。

        terminate、运行级的错误照旧失败；兜底的输出写不进变量池时也按终止处理。
        """
        chosen = None if outcome.error is None else fallback(planned, outcome.error)
        if outcome.status != "failed" or chosen is None:
            return outcome, False
        try:
            written = self._pool.write_outputs(planned.id, chosen.outputs, chosen.decls)
        except NodeExecutionError as exc:
            logger.warning("节点兜底的输出写不进变量池（%s），按终止处理：node=%s", exc, planned.id)
            return outcome, False
        detail = {**(outcome.detail or {}), ERROR_HANDLING_KEY: chosen.handling}
        return replace(outcome, outputs=written, handles=(chosen.handle,), detail=detail), True

    def _settle_tap(self, node_id: str, outcome: NodeOutcome, *, rescued: bool) -> None:
        """成功时关上，转发它的回复节点随后渲染剩下的模板；暂停时以失败关上，回复节点随它停下。

        按默认值兜底时先写进默认的 text，接在已经交出的文本后面，再按成功关上。
        失败时不关：转发它的回复节点接着等，由调度随运行一起取消，错误只记在这个节点上。
        """
        tap = self._unread_tap(node_id) if rescued else self._taps.get(node_id)
        if tap is None or (outcome.status == "failed" and not rescued):
            return
        if rescued:
            text = outcome.outputs.get(STREAM_OUTPUT)
            tap.write(text if isinstance(text, str) else "")
        tap.close(ok=outcome.status == "succeeded" or rescued)

    def _step_usage(
        self,
        planned: PlannedNode,
        step: StepRecord,
        ctx: EngineNodeContext,
        measured: tuple[NodeOutcome, StepUsage],
    ) -> StepUsage:
        """各次尝试的合计，容器再加上各轮内部步骤的；一轮里的步骤记到容器的步骤上。"""
        outcome, spent = measured
        usage = add_usage(spent, self._book.step_usage(planned.id, outcome.usage, ctx.charged))
        usage = add_usage(usage, self._shared.tally.take(step.id))
        if self._place is not None:
            self._shared.tally.add(self._place.parent_step_id, usage)
        return usage

    def _end_step(
        self,
        step: StepRecord,
        ctx: EngineNodeContext,
        outcome: NodeOutcome,
        measured: tuple[StepUsage, bool],
    ) -> None:
        usage, rescued = measured
        step.status = _STEP_STATUS[outcome.status]
        # 暂停的步骤还没结束：恢复后接着用，真正结束时再写结束时间
        step.ended_at = None if outcome.status == "paused" else self._services.now()
        step.input = self._step_input(step.node_id)
        kept = outcome.status == "succeeded" or rescued
        step.output = dict(outcome.outputs) if kept and outcome.outputs else None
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

    def _end_event(
        self, step: StepRecord, outcome: NodeOutcome, measured: tuple[StepUsage, int, bool]
    ) -> NodeEndData:
        usage, elapsed_ms, rescued = measured
        error = outcome.error
        kept = outcome.status == "succeeded" or rescued
        reported = None
        if error is not None:
            reported = EventError(code=error.code.value, message=error.message)
        return NodeEndData(
            node_id=step.node_id,
            step_id=str(step.id),
            status=outcome.status,
            elapsed_ms=elapsed_ms,
            tokens=TokenCount(input=usage.input_tokens, output=usage.output_tokens),
            output_preview=outputs_preview(outcome.outputs) if kept else None,
            error=reported,
            **self._event_fields(),
        )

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
            return failed(exc.code, storable(exc.message))
        except Exception:
            logger.exception("节点执行出错：run=%s node=%s", self._shared.run_id, planned.id)
            return failed(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE)
        return self._accept(planned, _storable(outcome))

    def _accept_pause(self, planned: PlannedNode, outcome: NodeOutcome) -> NodeOutcome:
        """主图里的节点可以暂停；容器一轮里的按 PAUSE_UNSUPPORTED 失败，再按错误策略处理。"""
        if self._place is None:
            return accept_pause(planned, outcome)
        usage, detail = outcome.usage, outcome.detail
        return failed(
            RunErrorCode.PAUSE_UNSUPPORTED, PAUSE_UNSUPPORTED_MESSAGE, usage=usage, detail=detail
        )

    def _accept(self, planned: PlannedNode, outcome: NodeOutcome) -> NodeOutcome:
        if outcome.status == "paused":
            return self._accept_pause(planned, outcome)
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
