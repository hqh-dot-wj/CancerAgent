"""主图和容器各轮共用的东西（docs/design/agent-v1.md 第 28.5 节），StepRunner 和 EngineBodyRuns 用。

- 执行次数按整次运行算：主图和每一轮的调度器共用一个 ExecutionCount；
- 容器步骤的用量是各轮内部步骤的合计（UsageTally），只用来显示，整次运行的用量按 RunBudget 算；
- 一轮里的步骤挂在容器的步骤下面（StepPlace）：步骤和事件带 parent_step_id、iteration_index，
  事件另带 iteration_total；幂等键的节点路径是「容器 id/第几轮/节点 id」。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from app.runtime.engine.context import StepUsage
from app.runtime.engine.node_context import add_usage
from app.runtime.engine.scheduler import ExecutionCount
from app.runtime.engine.spec import RunServices

__all__ = ["RunShared", "StepPlace", "UsageTally"]


@dataclass(frozen=True, slots=True)
class StepPlace:
    """容器一轮里的步骤挂在哪儿：容器的步骤、容器 id、第几轮（从 0 起）、迭代的总项数。"""

    parent_step_id: uuid.UUID
    container_id: str
    index: int
    total: int | None = None

    def node_path(self, node_id: str) -> str:
        """幂等键的节点路径。"""
        return f"{self.container_id}/{self.index}/{node_id}"

    def event_fields(self) -> dict[str, Any]:
        """node.start、node.end 里的位置。"""
        return {
            "parent_step_id": str(self.parent_step_id),
            "iteration_index": self.index,
            "iteration_total": self.total,
        }


@dataclass(slots=True)
class UsageTally:
    """容器步骤的用量：步骤 id → 各轮内部步骤用量的合计，容器的步骤收尾时取走。"""

    totals: dict[uuid.UUID, StepUsage] = field(default_factory=dict)

    def add(self, step_id: uuid.UUID, usage: StepUsage) -> None:
        self.totals[step_id] = add_usage(self.totals.get(step_id, StepUsage()), usage)

    def take(self, step_id: uuid.UUID) -> StepUsage:
        return self.totals.pop(step_id, StepUsage())


@dataclass(frozen=True, slots=True)
class RunShared:
    """一次执行里各个 StepRunner 共用的：步骤和事件的出口、执行器、执行次数、容器步骤的用量。"""

    run_id: uuid.UUID
    services: RunServices
    counter: ExecutionCount
    max_parallel: int
    tally: UsageTally = field(default_factory=UsageTally)
