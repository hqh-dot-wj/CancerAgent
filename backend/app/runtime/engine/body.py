"""容器的一轮（docs/design/agent-v1.md 第 28.5 节）：BodyRuns 的实现，在 execution.py 里装配。

迭代、循环的执行器经 ctx.run_body(round) 跑一轮：

- 每轮一个调度器跑容器的内部计划（ExecutionPlan.bodies），起点是 body 连向的节点；
- 变量池是主图池上的一层（pool.RoundPool）：容器变量先放进这一层，内部节点的输出只写这一层，
  这一轮结束就丢掉；会话变量照旧写主图的池；
- 内部的步骤挂在容器的步骤下面；执行次数、token、截止时间按整次运行算，取消标记也是同一个
  （run_shared.py、node_context.RunBudget）；
- 这一轮跑完，collect 里的引用按这一层取值，没跑到的为 None；
- 内部节点失败、错误策略也没兜住，这一轮就失败，错误原样交回执行器，由执行器加上第几项、第几轮；
  运行被取消时抛 RunCancelledError，容器节点随运行一起取消。容器节点的任务被取消时，
  这一轮的调度器随之取消还在跑的内部节点，步骤标为 cancelled。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from app.runtime.engine.context import (
    BodyResult,
    BodyRound,
    NodeError,
    NodeExecutionError,
    PlannedNode,
    RunCancelledError,
    VarKey,
)
from app.runtime.engine.node_context import RunScope
from app.runtime.engine.pausing import PauseBook
from app.runtime.engine.plan import ExecutionPlan
from app.runtime.engine.pool import RoundPool
from app.runtime.engine.run_shared import RunShared, StepPlace
from app.runtime.engine.scheduler import INTERNAL_MESSAGE, Scheduler, Stop
from app.runtime.engine.step_runner import StepRunner
from app.runtime.enums import RunErrorCode, RunStatus

__all__ = ["EngineBodyRuns"]

logger = logging.getLogger("app.runtime.engine")


class EngineBodyRuns:
    """scope 是主图的 RunScope，不带 bodies：容器不能嵌套，内部再调 run_body 就是引擎的错。"""

    def __init__(self, plan: ExecutionPlan, scope: RunScope, shared: RunShared) -> None:
        self._bodies = plan.bodies
        self._scope = scope
        self._shared = shared

    async def run(self, container: PlannedNode, step_id: str, iteration: BodyRound) -> BodyResult:
        body = self._bodies.get(container.id)
        if body is None:
            logger.error("容器没有内部的执行计划：node=%s", container.id)
            raise NodeExecutionError(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE)
        layer = RoundPool(self._scope.pool, {container.id: iteration.values})
        services = self._shared.services
        runner = StepRunner(
            body,
            replace(self._scope, pool=layer),
            self._shared,
            # 一轮里的节点不能暂停，账本是空的：从开始跑起、没有要恢复的
            book=PauseBook(self._shared.run_id, None, services.steps, services.now),
            place=StepPlace(uuid.UUID(step_id), container.id, iteration.index, iteration.total),
        )
        scheduler = Scheduler(
            body,
            runner,
            max_parallel=self._shared.max_parallel,
            counter=self._shared.counter,
            deadline=self._scope.budget.deadline,
            clock=services.clock,
        )
        stop = await scheduler.run()
        return _round_result(stop, {key: layer.get(*key) for key in iteration.collect})


def _round_result(stop: Stop | None, values: Mapping[VarKey, Any]) -> BodyResult:
    """调度正常跑完为成功；取消抛 RunCancelledError；别的原因（失败、超限、超时）这一轮失败。"""
    if stop is None:
        return BodyResult("succeeded", values)
    if stop.status == RunStatus.CANCELLED:
        raise RunCancelledError
    error = stop.error or NodeError(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE)
    return BodyResult("failed", values, error)
