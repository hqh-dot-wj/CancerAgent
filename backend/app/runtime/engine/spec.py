"""一次运行在内存里执行要的输入、依赖和结果（docs/design/agent-v1.md 第 14.2、14.7、14.10 节）。

RunExecution 用；从 execution.py 拆出来，那边照旧导出这些名字。
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.agent.dsl import NodeType
from app.runtime.engine.context import (
    ChildRuns,
    HistoryTurn,
    NoChildRuns,
    NodeError,
    NodeExecutor,
    NoRunFiles,
    RunFiles,
    RunMeta,
    RuntimeModelHub,
    RuntimeRetrieval,
)
from app.runtime.engine.node_context import (
    DEFAULT_PENDING_MAX_MINUTES,
    DEFAULT_PENDING_MINUTES,
    MissedQuery,
)
from app.runtime.engine.pause_state import Carried, PauseOutcome
from app.runtime.engine.plan import ExecutionPlan
from app.runtime.engine.pool import VariablePool
from app.runtime.engine.progress import GraphProgress, Resume
from app.runtime.engine.publisher import EventPublisher
from app.runtime.engine.steps import StepSink
from app.runtime.enums import RunStatus
from app.toolhub.service import ToolhubService

__all__ = [
    "ExecutionLimits",
    "ExecutorLookup",
    "RunResult",
    "RunServices",
    "RunSpec",
    "utcnow",
]

ExecutorLookup = Callable[[NodeType], NodeExecutor]


def utcnow() -> datetime:
    return datetime.now(tz=UTC)


@dataclass(frozen=True, slots=True)
class ExecutionLimits:
    """整次运行的上限（第 14.10 节）：快照里合并好的 limits，加上平台的并发数。"""

    max_parallel: int
    max_node_executions: int
    timeout_seconds: float
    max_run_tokens: int
    # 待处理项（第 5.3 节）：工具确认等多久，人工输入最多等多久；分钟
    pending_confirmation_minutes: int = DEFAULT_PENDING_MINUTES
    pending_max_minutes: int = DEFAULT_PENDING_MAX_MINUTES


@dataclass(frozen=True, slots=True)
class RunSpec:
    run_id: uuid.UUID
    meta: RunMeta
    plan: ExecutionPlan
    pool: VariablePool
    history: tuple[HistoryTurn, ...]
    limits: ExecutionLimits
    # 按存下的进度接着调度（从这里往下跑、暂停恢复）；None 是从开始节点跑起
    resume: Resume | None = None
    # 暂停恢复时从上一段接过来的现场；这时 resume 是 carried.resume
    carried: Carried | None = None


@dataclass(frozen=True, slots=True)
class RunServices:
    publisher: EventPublisher
    steps: StepSink
    model_hub: RuntimeModelHub
    retrieval: RuntimeRetrieval
    toolhub: ToolhubService
    executors: ExecutorLookup
    clock: Callable[[], float] = time.monotonic
    now: Callable[[], datetime] = utcnow
    # 子运行（第 28.5 节）：launcher 装配 engine/children.py 的实现，单元测试的替身不用
    children: ChildRuns = field(default_factory=NoChildRuns)
    # 技能的产出文件（store-v1.md 10.5）：launcher 装配 engine/files.py 的实现
    files: RunFiles = field(default_factory=NoRunFiles)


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
    # status 为 paused 时：要存进 run.state 的现场和待处理项
    pause: PauseOutcome | None = None
