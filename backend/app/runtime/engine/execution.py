"""一次运行在内存里的执行（docs/design/agent-v1.md 第 14.2–14.7、14.10、16、28.5 节）。

装配一次执行：变量池、上限计数、回复节点的排序、暂停账本（pausing.py），主图的调度器（Scheduler）
和跑一步节点的 StepRunner（step_runner.py，含错误策略），容器的一轮（body.py）；
跑完以后整理结果。这里不碰数据库：步骤交给 StepSink，事件交给 EventPublisher，
单元测试换成内存里的替身就能跑整张图。

- 按存下的进度接着跑（RunSpec.resume）：已有结论的回复节点开始前就记为结束，后面的回复节点不等它；
  结束时把图上的进度交给调用方（RunResult.progress），存进 run.state.graph。
- 暂停（第 14.7 节）：节点返回 paused，步骤改为 paused，发 node.end(status=paused)，
  调度不再启动新节点；这一段以 paused 结束时，RunResult.pause 是要存进 run.state 的现场。
  恢复（RunSpec.carried）时暂停中的节点沿用原来的步骤、重发 node.start，交给执行器的 resume；
  运行超时、执行次数、token 接着上一段算。
- 容器的一轮和主图共用执行次数、token、截止时间和取消标记；用量里的 node_executions 含各轮的节点。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.agent.dsl import NS_CONV
from app.agent.enums import AgentKind
from app.runtime.engine.body import EngineBodyRuns
from app.runtime.engine.context import NodeError
from app.runtime.engine.events import DeltaData, RunEventName
from app.runtime.engine.node_context import PendingPolicy, RunBudget, RunScope
from app.runtime.engine.pause_state import PauseOutcome
from app.runtime.engine.pausing import PauseBook
from app.runtime.engine.run_shared import RunShared
from app.runtime.engine.scheduler import ExecutionCount, Scheduler, Stop
from app.runtime.engine.spec import (
    ExecutionLimits,
    ExecutorLookup,
    RunResult,
    RunServices,
    RunSpec,
)
from app.runtime.engine.step_runner import StepRunner
from app.runtime.engine.streaming import AnswerSequencer
from app.runtime.enums import RunErrorCode, RunStatus

__all__ = [
    "ExecutionLimits",
    "ExecutorLookup",
    "RunExecution",
    "RunResult",
    "RunServices",
    "RunSpec",
]

MS_PER_SECOND = 1000
END_NOT_REACHED_MESSAGE = "运行结束时，结束节点没有执行"


class RunExecution:
    """一次运行的一段：从开始跑起，或从暂停处接着跑。cancel、interrupt 由后台巡视调用。"""

    def __init__(self, spec: RunSpec, services: RunServices) -> None:
        self._spec = spec
        self._plan = spec.plan
        self._pool = spec.pool
        self._clock = services.clock
        self._publisher = services.publisher
        self._started = services.clock()
        self._book = PauseBook(spec.run_id, spec.carried, services.steps, services.now)
        deadline = self._started + self._book.time_left(spec.limits.timeout_seconds)
        self._budget = RunBudget(spec.limits.max_run_tokens, deadline, services.clock)
        self._sequencer = AnswerSequencer(spec.plan.answers, self._publish_delta)
        self._book.restore(self._budget, self._sequencer)
        # 暂停恢复时接着上一段的次数；容器各轮的调度器也计在这一个上
        counter = ExecutionCount(spec.limits.max_node_executions, self._book.executions)
        shared = RunShared(spec.run_id, services, counter, spec.limits.max_parallel)
        scope = self._build_scope(services)
        self._runner = StepRunner(
            spec.plan,
            replace(scope, bodies=EngineBodyRuns(spec.plan, scope, shared)),
            shared,
            book=self._book,
        )
        self._scheduler = Scheduler(
            spec.plan,
            self._runner,
            max_parallel=spec.limits.max_parallel,
            counter=counter,
            deadline=deadline,
            clock=services.clock,
            resume=spec.resume,
        )

    def _build_scope(self, services: RunServices) -> RunScope:
        """各个步骤共用的东西；容器的一轮在它上面换掉变量池。"""
        spec = self._spec
        return RunScope(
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
            children=services.children,
            files=services.files,
        )

    def cancel(self) -> None:
        """收到取消标记：执行器下次 check_cancelled 时抛出，正在跑的节点任务被取消。

        容器节点的任务被取消时，各轮的调度器随之取消它们还在跑的内部节点。
        """
        self._budget.cancelled = True
        self._scheduler.stop(Stop(RunStatus.CANCELLED))

    def interrupt(self, error: NodeError) -> None:
        """心跳写不进去了（运行已被巡检标为中断）：停下来，结束时的条件 UPDATE 不会成功。"""
        self._budget.cancelled = True
        self._scheduler.stop(Stop(RunStatus.FAILED, error))

    async def execute(self) -> RunResult:
        await self._settle_resumed_answers()
        stop = await self._scheduler.run()
        self._runner.close_taps()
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

    async def _publish_delta(self, node_id: str, text: str) -> None:
        delta = DeltaData(node_id=node_id, text=text)
        await self._publisher.publish(RunEventName.DELTA, delta)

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
